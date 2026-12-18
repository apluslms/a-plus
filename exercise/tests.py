import json
import urllib
from datetime import datetime, timedelta
from fractions import Fraction
from html.parser import HTMLParser
from unittest.mock import MagicMock, Mock, patch

from django.conf import settings
from django.contrib import admin
from django.contrib.auth.models import User
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.test import SimpleTestCase, TestCase, override_settings
from django.test.client import RequestFactory
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.datastructures import MultiValueDict
from rest_framework.test import APIClient

from course.models import Course, CourseInstance, CourseHook, CourseModule, \
    LearningObjectCategory, SubmissionTag, UserTag, UserTagging
from deviations.models import DeadlineRuleDeviation, \
    MaxSubmissionsRuleDeviation
from exercise.async_views import _post_async_submission
from exercise.api.csv.aggregate_points import aggregate_points
from exercise.cache.points import ExercisePoints
from exercise.exercise_models import build_upload_dir
from exercise.exercisecollection_models import ExerciseCollection
from exercise.models import BaseExercise, StaticExercise, \
    ExerciseWithAttachment, Submission, SubmittedFile, LearningObject, \
    RevealRule, CourseChapter, SubmissionTagging, LTIExercise
from external_services.models import LTIService
from exercise.protocol.exercise_page import ExercisePage
from exercise.reveal_states import ExerciseRevealState, ModuleRevealState
from exercise.submission_models import PendingSubmission
from exercise.submission_models import build_upload_dir as build_upload_dir_for_submission_model
from exercise.tasks import regrade_exercises
from exercise.templatetags.exercise import percent
from lib.api.authentication import get_graderauth_submission_params
from lib.helpers import build_aplus_url, update_url_params
from aplus.celery import retry_submissions


class PercentFilterTest(SimpleTestCase):
    def test_whole_percentages_are_not_truncated_by_float_precision(self):
        for percentage in range(101):
            with self.subTest(percentage=percentage):
                self.assertEqual(percent(percentage / 100), percentage)

    def test_fractional_percentages_round_to_nearest_integer(self):
        for value, expected in ((0.294, 29), (0.296, 30)):
            with self.subTest(value=value):
                self.assertEqual(percent(value), expected)


class InvalidatedSubmissionRetryTest(SimpleTestCase):
    def test_invalidated_pending_submission_is_not_retried(self):
        submission = Mock(status=Submission.STATUS.INVALIDATED)
        submission.STATUS = Submission.STATUS
        pending = Mock(submission=submission)

        for stable in (False, True):
            with self.subTest(stable=stable), patch('exercise.submission_models.PendingSubmission.objects') as manager:
                manager.is_grader_stable.return_value = stable
                manager.values_list.return_value = [1]
                manager.get.return_value = pending
                manager.filter.return_value = [pending]
                retry_submissions()

            pending.delete.assert_called_once_with()
            submission.set_error.assert_not_called()
            submission.exercise.grade.assert_not_called()
            pending.reset_mock()

    def test_retry_handles_empty_or_concurrently_removed_pending_submissions(self) -> None:
        for submission_ids in ([], [1]):
            with (
                self.subTest(submission_ids=submission_ids),
                patch('exercise.submission_models.PendingSubmission.objects') as manager,
            ):
                manager.is_grader_stable.return_value = False
                manager.values_list.return_value = submission_ids
                manager.get.side_effect = PendingSubmission.DoesNotExist

                retry_submissions()

                if submission_ids:
                    manager.get.assert_called_once_with(pk=1)
                else:
                    manager.get.assert_not_called()

    def test_bulk_regrade_skips_submission_invalidated_after_selection(self):
        submission = Mock(status=Submission.STATUS.READY)
        submission.refresh_from_db.side_effect = lambda **_kwargs: setattr(
            submission, 'status', Submission.STATUS.INVALIDATED
        )
        exercise = Mock()
        queryset = MagicMock()
        queryset.__iter__.return_value = iter([submission])
        exercise.submissions.exclude.return_value.defer.return_value = queryset

        with (
            patch('exercise.tasks.BaseExercise.objects.get', return_value=exercise),
            patch('exercise.tasks.ExerciseTask.objects.get'),
        ):
            regrade_exercises.run(1, 'all')

        submission.refresh_from_db.assert_called_once_with(fields=['status'])
        exercise.grade.assert_not_called()

class ExerciseTestBase(TestCase):
    @classmethod
    def setUpTestData(cls): # pylint: disable=too-many-statements
        cls.user = User(username="testUser", first_name="First", last_name="Last")
        cls.user.set_password("testPassword")
        cls.user.save()
        cls.user.userprofile.student_id = '123456'
        cls.user.userprofile.organization = settings.LOCAL_ORGANIZATION
        cls.user.userprofile.save()

        cls.grader = User(username="grader")
        cls.grader.set_password("graderPassword")
        cls.grader.save()

        cls.teacher = User(username="staff", is_staff=True)
        cls.teacher.set_password("staffPassword")
        cls.teacher.save()

        cls.user2 = User(username="testUser2", first_name="Strange", last_name="Fellow")
        cls.user2.set_password("testPassword2")
        cls.user2.save()
        cls.user2.userprofile.student_id = '654321'
        cls.user2.userprofile.organization = settings.LOCAL_ORGANIZATION
        cls.user2.userprofile.save()

        cls.course = Course.objects.create(
            name="test course",
            code="123456",
            url="Course-Url"
        )

        cls.today = timezone.now()
        cls.yesterday = cls.today - timedelta(days=1)
        cls.tomorrow = cls.today + timedelta(days=1)
        cls.two_days_from_now = cls.tomorrow + timedelta(days=1)
        cls.three_days_from_now = cls.two_days_from_now + timedelta(days=1)

        cls.course_instance = CourseInstance.objects.create(
            instance_name="Fall 2011 day 1",
            enrollment_starting_time=cls.yesterday,
            starting_time=cls.today,
            ending_time=cls.tomorrow,
            course=cls.course,
            url="T-00.1000_d1",
            view_content_to=CourseInstance.VIEW_ACCESS.ENROLLMENT_AUDIENCE,
        )
        cls.course_instance.add_teacher(cls.teacher.userprofile)
        cls.course_instance.add_assistant(cls.grader.userprofile)

        cls.course_module = CourseModule.objects.create(
            name="test module",
            url="test-module",
            points_to_pass=15,
            course_instance=cls.course_instance,
            opening_time=cls.today,
            closing_time=cls.tomorrow
        )

        cls.course_module_with_late_submissions_allowed = CourseModule.objects.create(
            name="test module",
            url="test-module-late",
            points_to_pass=50,
            course_instance=cls.course_instance,
            opening_time=cls.today,
            closing_time=cls.tomorrow,
            late_submissions_allowed=True,
            late_submission_deadline=cls.two_days_from_now,
            late_submission_penalty=0.2
        )

        cls.old_course_module = CourseModule.objects.create(
            name="test module",
            url="test-module-old",
            points_to_pass=15,
            course_instance=cls.course_instance,
            opening_time=cls.yesterday,
            closing_time=cls.today
        )

        cls.reading_open_course_module = CourseModule.objects.create(
            name="test module",
            url="test-module-reading-open",
            points_to_pass=15,
            course_instance=cls.course_instance,
            reading_opening_time=cls.yesterday,
            opening_time=cls.tomorrow,
            closing_time=cls.two_days_from_now
        )

        cls.learning_object_category = LearningObjectCategory.objects.create(
            name="test category",
            course_instance=cls.course_instance,
            points_to_pass=5
        )

        cls.hidden_learning_object_category = LearningObjectCategory.objects.create(
            name="hidden category",
            course_instance=cls.course_instance
        )
        #cls.hidden_learning_object_category.hidden_to.add(cls.user.userprofile)

        cls.learning_object = LearningObject.objects.create(
            name="test learning object",
            course_module=cls.course_module,
            category=cls.learning_object_category,
            url="l1",
        )

        # Learning object names are not unique, so this object really is not
        # broken despite the variable name.
        cls.broken_learning_object = LearningObject.objects.create(
            name="test learning object",
            course_module=cls.course_module_with_late_submissions_allowed,
            category=cls.learning_object_category,
            url="l2",
        )

        cls.base_exercise = BaseExercise.objects.create(
            order=1,
            name="test exercise",
            course_module=cls.course_module,
            category=cls.learning_object_category,
            url="b1",
            max_submissions=1,
        )

        cls.static_exercise = StaticExercise.objects.create(
            order=2,
            name="test exercise 2",
            course_module=cls.course_module,
            category=cls.learning_object_category,
            url="s2",
            max_points=50,
            points_to_pass=50,
            service_url="/testServiceURL",
            exercise_page_content="test_page_content",
            submission_page_content="test_submission_content"
        )

        cls.exercise_with_attachment = ExerciseWithAttachment.objects.create(
            order=3,
            name="test exercise 3",
            course_module=cls.course_module,
            category=cls.learning_object_category,
            url="a1",
            max_points=50,
            points_to_pass=50,
            max_submissions=0,
            files_to_submit="test1.txt|test2.txt|img.png",
            content="test_instructions"
        )

        cls.old_base_exercise = BaseExercise.objects.create(
            name="test exercise",
            course_module=cls.old_course_module,
            category=cls.learning_object_category,
            url="b2",
            max_submissions=1
        )

        cls.exercise_in_reading_time = BaseExercise.objects.create(
            order=1,
            name="test exercise",
            course_module=cls.reading_open_course_module,
            category=cls.learning_object_category,
            url="b1",
            max_submissions=1,
        )

        cls.base_exercise_with_late_submission_allowed = BaseExercise.objects.create(
            name="test exercise with late submissions allowed",
            course_module=cls.course_module_with_late_submissions_allowed,
            category=cls.learning_object_category,
            url="b3",
        )

        cls.enrollment_exercise = BaseExercise.objects.create(
            name="test enrollment exercise",
            course_module=cls.old_course_module,
            category=cls.learning_object_category,
            url="enroll-exercise",
            max_submissions=1,
            status="enrollment",
        )

        cls.submission = Submission.objects.create(
            exercise=cls.base_exercise,
            grader=cls.grader.userprofile
        )
        cls.submission.submitters.add(cls.user.userprofile)

        cls.submission_with_two_submitters = Submission.objects.create(
            exercise=cls.base_exercise,
            grader=cls.grader.userprofile
        )
        cls.submission_with_two_submitters.submitters.add(cls.user.userprofile)
        cls.submission_with_two_submitters.submitters.add(cls.user2.userprofile)

        cls.late_submission = Submission.objects.create(
            exercise=cls.base_exercise,
            grader=cls.grader.userprofile
        )
        cls.late_submission.submission_time = cls.two_days_from_now
        cls.late_submission.submitters.add(cls.user.userprofile)

        cls.submission_when_late_allowed = Submission.objects.create(
            exercise=cls.base_exercise_with_late_submission_allowed,
            grader=cls.grader.userprofile
        )
        cls.submission_when_late_allowed.submitters.add(cls.user.userprofile)

        cls.late_submission_when_late_allowed = Submission.objects.create(
            exercise=cls.base_exercise_with_late_submission_allowed,
            grader=cls.grader.userprofile
        )
        cls.late_submission_when_late_allowed.submission_time = cls.two_days_from_now
        cls.late_submission_when_late_allowed.submitters.add(cls.user.userprofile)

        cls.late_late_submission_when_late_allowed = Submission.objects.create(
            exercise=cls.base_exercise_with_late_submission_allowed,
            grader=cls.grader.userprofile
        )
        cls.late_late_submission_when_late_allowed.submission_time = cls.three_days_from_now
        cls.late_late_submission_when_late_allowed.submitters.add(cls.user.userprofile)

        cls.course_hook = CourseHook.objects.create(
            hook_url="http://localhost/test_hook_url",
            course_instance=cls.course_instance
        )

        cls.deadline_rule_deviation = DeadlineRuleDeviation.objects.create(
            exercise=cls.exercise_with_attachment,
            submitter=cls.user.userprofile,
            granter=cls.teacher.userprofile,
            extra_seconds=24*60*60  # One day
        )


class ExerciseTest(ExerciseTestBase):
    def test_learning_object_category_unicode_string(self):
        self.assertEqual("test category", str(self.learning_object_category))
        self.assertEqual("hidden category", str(self.hidden_learning_object_category))

    #def test_learning_object_category_hiding(self):
    #    self.assertFalse(self.learning_object_category.is_hidden_to(self.user.userprofile))
    #    self.assertFalse(self.learning_object_category.is_hidden_to(self.grader.userprofile))
    #    self.assertTrue(self.hidden_learning_object_category.is_hidden_to(self.user.userprofile))
    #    self.assertFalse(self.hidden_learning_object_category.is_hidden_to(self.grader.userprofile))

    #    self.hidden_learning_object_category.set_hidden_to(self.user.userprofile, False)
    #    self.hidden_learning_object_category.set_hidden_to(self.grader.userprofile)

    #    self.assertFalse(self.hidden_learning_object_category.is_hidden_to(self.user.userprofile))
    #    self.assertTrue(self.hidden_learning_object_category.is_hidden_to(self.grader.userprofile))

    #    self.hidden_learning_object_category.set_hidden_to(self.user.userprofile, True)
    #    self.hidden_learning_object_category.set_hidden_to(self.grader.userprofile, False)

    #    self.assertTrue(self.hidden_learning_object_category.is_hidden_to(self.user.userprofile))
    #    self.assertFalse(self.hidden_learning_object_category.is_hidden_to(self.grader.userprofile))

    def test_learning_object_clean(self):
        try:
            self.learning_object.clean()
            self.broken_learning_object.clean() # should validate since it really is not broken
        except ValidationError:
            self.fail()

    def test_learning_object_course_instance(self):
        self.assertEqual(self.course_instance, self.learning_object.course_instance)
        self.assertEqual(self.course_instance, self.broken_learning_object.course_instance)

    def test_base_exercise_one_has_submissions(self):
        self.assertFalse(self.base_exercise.one_has_submissions([self.user.userprofile])[0])
        self.assertTrue(self.static_exercise.one_has_submissions([self.user.userprofile])[0])
        self.assertTrue(self.exercise_with_attachment.one_has_submissions([self.user.userprofile])[0])
        self.submission.set_error()
        self.submission.save()
        self.submission_with_two_submitters.set_error()
        self.submission_with_two_submitters.save()
        self.late_submission.set_error()
        self.late_submission.save()
        self.assertTrue(self.base_exercise.one_has_submissions([self.user.userprofile])[0])

    def test_base_exercise_max_submissions(self):
        self.assertEqual(1, self.base_exercise.max_submissions_for_student(self.user.userprofile))
        self.assertEqual(10, self.static_exercise.max_submissions_for_student(self.user.userprofile))
        self.assertEqual(0, self.exercise_with_attachment.max_submissions_for_student(self.user.userprofile))

    def test_base_exercise_submissions_for_student(self):
        self.assertEqual(3, len(self.base_exercise.get_submissions_for_student(self.user.userprofile)))
        self.assertEqual(0, len(self.static_exercise.get_submissions_for_student(self.user.userprofile)))
        self.assertEqual(0, len(self.exercise_with_attachment.get_submissions_for_student(self.user.userprofile)))
        self.submission.set_error()
        self.submission.save()
        self.assertEqual(3, len(self.base_exercise.get_submissions_for_student(self.user.userprofile)))
        self.assertEqual(2, len(self.base_exercise.get_submissions_for_student(self.user.userprofile, True)))

    def test_base_exercise_is_open(self):
        self.assertTrue(self.base_exercise.is_open())
        self.assertTrue(self.static_exercise.is_open())
        self.assertTrue(self.exercise_with_attachment.is_open())
        self.assertFalse(self.old_base_exercise.is_open())
        self.assertFalse(self.base_exercise.is_open(self.yesterday))
        self.assertFalse(self.static_exercise.is_open(self.yesterday))
        self.assertFalse(self.exercise_with_attachment.is_open(self.yesterday))
        self.assertTrue(self.old_base_exercise.is_open(self.yesterday))
        self.assertTrue(self.base_exercise.is_open(self.tomorrow))
        self.assertTrue(self.static_exercise.is_open(self.tomorrow))
        self.assertTrue(self.exercise_with_attachment.is_open(self.tomorrow))
        self.assertFalse(self.old_base_exercise.is_open(self.tomorrow))
        self.assertFalse(self.exercise_in_reading_time.is_open())
        self.assertTrue(self.exercise_in_reading_time.is_open(self.tomorrow))

    def test_enrollment_exercise_access(self):
        # The module has closed now.
        # Enrollment exercise should be submittable even after the module closing time.
        self.assertEqual(self.enrollment_exercise.check_submission_allowed(self.user.userprofile)[0],
            BaseExercise.SUBMIT_STATUS.ALLOWED)

        # The module closed yesterday.
        self.old_course_module.closing_time = self.yesterday
        self.old_course_module.save()
        self.assertEqual(self.enrollment_exercise.check_submission_allowed(self.user.userprofile)[0],
            BaseExercise.SUBMIT_STATUS.ALLOWED)

        # The module is currently open.
        self.old_course_module.opening_time = self.yesterday
        self.old_course_module.closing_time = self.tomorrow
        self.old_course_module.save()
        self.assertEqual(self.enrollment_exercise.check_submission_allowed(self.user.userprofile)[0],
            BaseExercise.SUBMIT_STATUS.ALLOWED)

        # The module has not yet opened.
        self.old_course_module.opening_time = self.tomorrow
        self.old_course_module.closing_time = self.two_days_from_now
        self.old_course_module.save()
        self.assertEqual(self.enrollment_exercise.check_submission_allowed(self.user.userprofile)[0],
            BaseExercise.SUBMIT_STATUS.ALLOWED)

    def test_base_exercise_one_has_access(self):
        self.assertTrue(self.base_exercise.one_has_access([self.user.userprofile])[0])
        self.assertTrue(self.static_exercise.one_has_access([self.user.userprofile])[0])
        self.assertTrue(self.exercise_with_attachment.one_has_access([self.user.userprofile])[0])
        self.assertFalse(self.old_base_exercise.one_has_access([self.user.userprofile])[0])
        self.assertFalse(self.base_exercise.one_has_access([self.user.userprofile], self.yesterday)[0])
        self.assertFalse(self.static_exercise.one_has_access([self.user.userprofile], self.yesterday)[0])
        self.assertFalse(self.exercise_with_attachment.one_has_access([self.user.userprofile], self.yesterday)[0])
        self.assertTrue(self.old_base_exercise.one_has_access([self.user.userprofile], self.yesterday)[0])
        self.assertTrue(self.base_exercise.one_has_access([self.user.userprofile], self.tomorrow)[0])
        self.assertTrue(self.static_exercise.one_has_access([self.user.userprofile], self.tomorrow)[0])
        self.assertTrue(self.exercise_with_attachment.one_has_access([self.user.userprofile], self.tomorrow)[0])
        self.assertFalse(self.old_base_exercise.one_has_access([self.user.userprofile], self.tomorrow)[0])
        self.assertFalse(self.exercise_in_reading_time.one_has_access([self.user.userprofile], self.today)[0])
        self.assertTrue(self.exercise_in_reading_time.one_has_access([self.user.userprofile], self.tomorrow)[0])

    def test_base_exercise_submission_allowed(self):
        status, alerts, _students = (
            self.base_exercise.check_submission_allowed(self.user.userprofile))
        self.assertNotEqual(status, self.base_exercise.SUBMIT_STATUS.ALLOWED)
        self.assertEqual(len(alerts['error_messages'] + alerts['warning_messages'] + alerts['info_messages']), 1)
        json.dumps(str(alerts))
        self.assertNotEqual(
            self.static_exercise.check_submission_allowed(self.user.userprofile)[0],
            self.static_exercise.SUBMIT_STATUS.ALLOWED)
        self.course_instance.enroll_student(self.user)
        self.assertEqual(
            self.static_exercise.check_submission_allowed(self.user.userprofile)[0],
            self.static_exercise.SUBMIT_STATUS.ALLOWED)
        self.assertEqual(
            self.exercise_with_attachment.check_submission_allowed(self.user.userprofile)[0],
            self.static_exercise.SUBMIT_STATUS.ALLOWED)
        self.assertNotEqual(
            self.old_base_exercise.check_submission_allowed(self.user.userprofile)[0],
            self.old_base_exercise.SUBMIT_STATUS.ALLOWED)

        self.assertEqual(
            self.base_exercise.check_submission_allowed(self.grader.userprofile)[0],
            self.base_exercise.SUBMIT_STATUS.ALLOWED)
        self.assertEqual(
            self.static_exercise.check_submission_allowed(self.grader.userprofile)[0],
            self.static_exercise.SUBMIT_STATUS.ALLOWED)
        self.assertEqual(
            self.exercise_with_attachment \
                .check_submission_allowed(self.grader.userprofile)[0],
            self.exercise_with_attachment.SUBMIT_STATUS.ALLOWED)
        self.assertEqual(
            self.old_base_exercise.check_submission_allowed(self.grader.userprofile)[0],
            self.old_base_exercise.SUBMIT_STATUS.ALLOWED)

    def test_base_exercise_submission_deviation(self):
        self.assertFalse(self.base_exercise.one_has_submissions([self.user.userprofile])[0])
        deviation = MaxSubmissionsRuleDeviation.objects.create( # pylint: disable=unused-variable
            exercise=self.base_exercise,
            submitter=self.user.userprofile,
            granter=self.teacher.userprofile,
            extra_submissions=3
        )
        self.assertTrue(self.base_exercise.one_has_submissions([self.user.userprofile])[0])

    def test_base_exercise_deadline_deviation(self):
        self.assertFalse(self.old_base_exercise.one_has_access([self.user.userprofile])[0])
        deviation = DeadlineRuleDeviation.objects.create( # pylint: disable=unused-variable
            exercise=self.old_base_exercise,
            submitter=self.user.userprofile,
            granter=self.teacher.userprofile,
            extra_seconds=10*24*60*60 # Ten days
        )
        self.assertTrue(self.old_base_exercise.one_has_access([self.user.userprofile])[0])

    def test_base_exercise_total_submission_count(self):
        self.assertEqual(self.base_exercise.get_total_submitter_count(), 2)
        self.assertEqual(self.static_exercise.get_total_submitter_count(), 0)
        self.assertEqual(self.exercise_with_attachment.get_total_submitter_count(), 0)

    def test_base_exercise_unicode_string(self):
        self.assertEqual("1.1 test exercise", str(self.base_exercise))
        self.assertEqual("1.2 test exercise 2", str(self.static_exercise))
        self.assertEqual("1.3 test exercise 3", str(self.exercise_with_attachment))

    def test_base_exercise_absolute_url(self):
        self.assertEqual("/Course-Url/T-00.1000_d1/test-module/b1/", self.base_exercise.get_absolute_url())
        self.assertEqual("/Course-Url/T-00.1000_d1/test-module/s2/", self.static_exercise.get_absolute_url())
        self.assertEqual("/Course-Url/T-00.1000_d1/test-module/a1/", self.exercise_with_attachment.get_absolute_url())

    def test_base_exercise_async_url(self):
        language = 'en'
        # the order of the parameters in the returned service url is non-deterministic,
        # so we check the parameters separately
        split_base_exercise_service_url = (
            self.base_exercise.
            _build_service_url(language, [self.user.userprofile], 1, 'exercise', 'service')
            .split("?")
        )
        split_static_exercise_service_url = (
            self.static_exercise
            ._build_service_url(language, [self.user.userprofile], 1, 'exercise', 'service')
            .split("?")
        )
        self.assertEqual("", split_base_exercise_service_url[0])
        self.assertEqual("/testServiceURL", split_static_exercise_service_url[0])
        # a quick hack to check whether the parameters are URL encoded
        self.assertFalse("/" in split_base_exercise_service_url[1] or ":" in split_base_exercise_service_url[1])
        self.assertFalse("/" in split_static_exercise_service_url[1] or ":" in split_static_exercise_service_url[1])
        # create dictionaries from the parameters and check each value.
        # Note: parse_qs changes encoding back to regular utf-8
        base_exercise_url_params = urllib.parse.parse_qs(split_base_exercise_service_url[1])
        static_exercise_url_params = urllib.parse.parse_qs(split_static_exercise_service_url[1])
        self.assertEqual(['100'], base_exercise_url_params['max_points'])
        expected = build_aplus_url("service")
        self.assertEqual(expected, base_exercise_url_params['submission_url'][0][:40])
        self.assertEqual(['50'], static_exercise_url_params['max_points'])
        self.assertEqual([expected], static_exercise_url_params['submission_url'])

    def test_static_exercise_load(self):
        request = RequestFactory().request(SERVER_NAME='localhost', SERVER_PORT='8001')
        static_exercise_page = self.static_exercise.load(request, [self.user.userprofile])
        self.assertIsInstance(static_exercise_page, ExercisePage)
        self.assertEqual("test_page_content", static_exercise_page.content)

    def test_static_exercise_grade(self):
        request = RequestFactory().request(SERVER_NAME='localhost', SERVER_PORT='8001')

        def dummy_get_response(request):
            return None

        SessionMiddleware(dummy_get_response).process_request(request)
        request.session.save()
        sub = Submission.objects.create_from_post(self.static_exercise, [self.user.userprofile], request)
        static_exercise_page = self.static_exercise.grade(request, sub)
        self.assertIsInstance(static_exercise_page, ExercisePage)
        self.assertTrue(static_exercise_page.is_accepted)
        self.assertEqual("test_submission_content", static_exercise_page.content)

    def test_exercise_upload_dir(self):
        self.assertEqual("course_instance_1/exercise_attachment_5/test_file_name",
                         build_upload_dir(self.exercise_with_attachment, "test_file_name"))

    def test_exercise_with_attachment_files_to_submit(self):
        files = self.exercise_with_attachment.get_files_to_submit()
        self.assertEqual(3, len(files))
        self.assertEqual("test1.txt", files[0])
        self.assertEqual("test2.txt", files[1])
        self.assertEqual("img.png", files[2])

    def test_exercise_with_attachment_load(self):
        request = RequestFactory().request(SERVER_NAME='localhost', SERVER_PORT='8001')
        exercise_with_attachment_page = self.exercise_with_attachment.load(request, [self.user.userprofile])
        self.assertIsInstance(exercise_with_attachment_page, ExercisePage)
        c = exercise_with_attachment_page.content
        self.assertTrue('test_instructions' in c)
        self.assertTrue('test1.txt' in c and 'test2.txt' in c and "img.png" in c)

    def test_submission_files(self):
        self.assertEqual(0, len(self.submission.files.all()))
        self.submission.add_files(MultiValueDict({
            "key1": ["test_file1.txt", "test_file2.txt"],
            "key2": ["test_image.png", "test_audio.wav", "test_pdf.pdf"]
        }))
        self.assertEqual(5, len(self.submission.files.all()))

    def test_submission_points(self):
        try:
            self.submission.set_points(10, 5)
            self.fail("Should not be able to set points higher than max points!")
        except AssertionError:
            self.submission.set_points(5, 10)
            self.assertEqual(50, self.submission.grade)
            self.late_submission_when_late_allowed.set_points(10, 10)
            self.assertEqual(80, self.late_submission_when_late_allowed.grade)

    def test_submission_late_penalty_applied(self):
        self.submission.set_points(5, 10)
        self.late_submission.set_points(5, 10)
        self.submission_when_late_allowed.set_points(5, 10)
        self.late_submission_when_late_allowed.set_points(5, 10)
        self.late_late_submission_when_late_allowed.set_points(5, 10)
        self.assertFalse(self.submission.late_penalty_applied)
        self.assertTrue(self.late_submission.late_penalty_applied is not None)
        self.assertAlmostEqual(self.late_submission.late_penalty_applied, 0.0)
        self.assertEqual(self.late_submission.service_points, 5)
        self.assertEqual(self.late_submission.grade, 50)
        self.assertFalse(self.submission_when_late_allowed.late_penalty_applied)
        self.assertTrue(self.late_submission_when_late_allowed.late_penalty_applied)
        self.assertTrue(self.late_late_submission_when_late_allowed.late_penalty_applied)
        self.assertAlmostEqual(self.late_late_submission_when_late_allowed.late_penalty_applied, 0.2)
        self.assertEqual(self.late_late_submission_when_late_allowed.service_points, 5)
        self.assertEqual(self.late_late_submission_when_late_allowed.grade, 40)
        deviation = DeadlineRuleDeviation.objects.create(
            exercise=self.base_exercise_with_late_submission_allowed,
            submitter=self.user.userprofile,
            granter=self.teacher.userprofile,
            extra_seconds=10*24*60*60,
            without_late_penalty=True
        )
        self.late_late_submission_when_late_allowed.set_points(5, 10)
        self.assertFalse(self.late_late_submission_when_late_allowed.late_penalty_applied)
        deviation.without_late_penalty=False
        deviation.save()
        self.late_late_submission_when_late_allowed.set_points(5, 10)
        self.assertAlmostEqual(self.late_late_submission_when_late_allowed.late_penalty_applied, 0.2)

    def test_submission_early_bonus_applied(self):
        module = self.course_module
        module.early_submission_bonus_in_use = True
        module.early_submission_bonus = 0.2
        module.early_submission_deadline = self.today + (self.tomorrow - self.today) / 2

        self.submission.submission_time = self.today
        self.submission.set_points(5, 10)
        self.assertEqual(self.submission.grade, 60)
        self.submission.set_points(5, 10, no_penalties=True)
        self.assertEqual(self.submission.grade, 60)

        self.submission.submission_time = module.early_submission_deadline
        self.submission.set_points(5, 10)
        self.assertEqual(self.submission.grade, 50)

        self.submission.submission_time = self.today
        module.early_submission_bonus_in_use = False
        self.submission.set_points(5, 10)
        self.assertEqual(self.submission.grade, 50)

        module.early_submission_bonus_in_use = True
        self.submission.set_points(10, 10)
        expected_grade = round(self.base_exercise.max_points * 1.2)
        self.assertEqual(self.submission.grade, expected_grade)
        self.submission.scale_grade_to(100)
        self.assertEqual(self.submission.grade, expected_grade)
        self.submission.scale_grade_to(50)
        self.assertEqual(self.submission.grade, 60)
        self.assertEqual(self.submission.manual_assessment_points, 50)

        self.submission.set_points(0.71, 1, no_penalties=True)
        self.submission.save()
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.service_points, 0)
        self.assertEqual(self.submission.manual_assessment_points, 71)

    def test_submission_early_bonus_time_steps(self):
        module = self.course_module
        module.early_submission_bonus_in_use = True
        module.early_submission_bonus = 0.2
        # Decay in 4 equal steps over 4 days: 15%, 10%, 5%, 0%.
        module.early_bonus_decay_steps = 4
        module.early_submission_deadline = self.today
        module.closing_time = self.today + timedelta(days=4)

        self.submission.submission_time = self.today - timedelta(seconds=1)
        self.submission.set_points(5, 10, no_penalties=True)
        self.assertEqual(self.submission.grade, 60)

        self.submission.submission_time = self.today
        self.submission.set_points(5, 10, no_penalties=True)
        self.assertEqual(self.submission.grade, 58)

        self.submission.submission_time = self.today + timedelta(days=1)
        self.submission.set_points(5, 10, no_penalties=True)
        self.assertEqual(self.submission.grade, 55)

        self.submission.submission_time = self.today + timedelta(days=2)
        self.submission.set_points(5, 10, no_penalties=True)
        self.assertEqual(self.submission.grade, 52)

        self.submission.submission_time = self.today + timedelta(days=3)
        self.submission.set_points(5, 10, no_penalties=True)
        self.assertEqual(self.submission.grade, 50)

    def test_linear_early_bonus_scales_awarded_grade_not_completion(self):
        module = self.course_module
        module.early_submission_bonus_in_use = True
        module.early_submission_bonus = 0.25
        module.early_submission_deadline = self.today + timedelta(hours=4)
        module.closing_time = self.today + timedelta(hours=8)
        module.early_bonus_decay_steps = 0

        for hours, grade, rate in (
            (4, 100, Fraction(1, 4)),
            (6, 90, Fraction(1, 8)),
            (8, 80, Fraction(0)),
        ):
            with self.subTest(hours=hours):
                self.submission.submission_time = self.today + timedelta(hours=hours)
                self.submission.set_points(8, 10, no_penalties=True)
                self.assertEqual(self.submission.grade, grade)
                self.assertEqual(self.submission.completion_points, 80)
                self.assertEqual(self.submission.applied_early_bonus, rate)

    def test_early_bonus_ends_before_the_late_penalty_starts(self):
        module = self.course_module_with_late_submissions_allowed
        module.early_submission_bonus_in_use = True
        module.early_submission_bonus = 0.4
        module.early_submission_deadline = self.today + timedelta(hours=4)
        module.closing_time = self.today + timedelta(hours=8)
        module.early_bonus_decay_steps = 0
        module.late_submission_penalty = 0.25
        submission = self.submission_when_late_allowed

        for submitted_at, bonus, penalty, grade, completion in (
            (self.today, Fraction(2, 5), None, 112, 80),
            (self.today + timedelta(hours=6), Fraction(1, 5), None, 96, 80),
            (module.closing_time, Fraction(0), None, 80, 80),
            (module.closing_time + timedelta(microseconds=1), Fraction(0), 0.25, 60, 60),
            (module.late_submission_deadline, Fraction(0), 0.25, 60, 60),
        ):
            with self.subTest(submitted_at=submitted_at):
                submission.submission_time = submitted_at
                submission.set_points(8, 10)
                self.assertEqual(submission.applied_early_bonus, bonus)
                self.assertEqual(submission.late_penalty_applied, penalty)
                self.assertEqual((submission.grade, submission.completion_points), (grade, completion))

    def test_manual_assessment_retains_outcomes_rounding(self) -> None:
        self.submission.base_grade = 2.5
        self.submission.early_submission_bonus_applied = 0.2
        self.submission.completion_grade = 3
        self.submission.grade = 3
        self.submission.grading_data = {'lti_msgid': 'outcomes-message'}

        self.assertEqual(self.submission.manual_assessment_points, 3)

    def test_submission_late_conversion(self):
        convert_submission_url = self.late_submission.get_url('submission-approve')
        response = self.client.get(convert_submission_url)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(self.late_submission.late_penalty_applied is None)


    def test_early_submission(self):
        self.course_module_with_late_submissions_allowed.opening_time = self.tomorrow
        submission = Submission.objects.create(
            exercise=self.base_exercise_with_late_submission_allowed,
            grader=self.grader.userprofile
        )
        submission.submitters.add(self.grader.userprofile)
        submission.set_points(10, 10)
        self.assertFalse(submission.late_penalty_applied)

    def test_unofficial_submission(self):
        self.course_module_with_late_submissions_allowed.late_submissions_allowed = False
        self.course_module_with_late_submissions_allowed.save()
        self.learning_object_category.accept_unofficial_submits = True
        self.learning_object_category.save()

        self.late_submission_when_late_allowed.set_points(10, 10)
        self.late_submission_when_late_allowed.set_ready()
        self.late_submission_when_late_allowed.save()
        self.assertEqual(self.late_submission_when_late_allowed.grade, 100)
        self.assertEqual(self.late_submission_when_late_allowed.status, Submission.STATUS.UNOFFICIAL)
        summary = ExercisePoints.get(self.base_exercise_with_late_submission_allowed, self.user)
        self.assertEqual(summary.submission_count, 2)
        self.assertEqual(summary.official_points, 0) # unofficial points are not shown here
        self.assertFalse(summary.graded)
        self.assertTrue(summary.unofficial)

        self.submission_when_late_allowed.set_points(5, 10)
        self.submission_when_late_allowed.set_ready()
        self.submission_when_late_allowed.save()
        self.assertEqual(self.submission_when_late_allowed.grade, 50)
        self.assertEqual(self.submission_when_late_allowed.status, Submission.STATUS.READY)
        summary = ExercisePoints.get(self.base_exercise_with_late_submission_allowed, self.user)
        self.assertEqual(summary.submission_count, 2)
        self.assertEqual(summary.official_points, 50)
        self.assertTrue(summary.graded)
        self.assertFalse(summary.unofficial)

        sub = Submission.objects.create(
            exercise=self.base_exercise_with_late_submission_allowed,
            grader=self.grader.userprofile
        )
        sub.submission_time = self.two_days_from_now + timedelta(days = 1)
        sub.save()
        sub.submitters.add(self.user.userprofile)
        sub.set_points(10, 10)
        sub.save()
        summary = ExercisePoints.get(self.base_exercise_with_late_submission_allowed, self.user)
        self.assertEqual(summary.submission_count, 2)
        self.assertEqual(summary.official_points, 50)
        self.assertTrue(summary.graded)
        self.assertFalse(summary.unofficial)

    def test_unofficial_max_submissions(self):
        self.learning_object_category.accept_unofficial_submits = True
        self.learning_object_category.save()
        res = self.base_exercise.one_has_submissions([self.user.userprofile])
        self.assertFalse(res[0] and len(res[1]) == 0)
        self.submission.set_points(1, 10)
        self.submission.set_ready()
        self.submission.save()
        self.assertEqual(self.submission.status, Submission.STATUS.UNOFFICIAL)

    def test_bonus_on_an_over_limit_submission_counts_only_after_approval(self):
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.4
        self.course_module.early_submission_deadline = self.today + timedelta(hours=4)
        self.course_module.save()
        self.learning_object_category.accept_unofficial_submits = True
        self.learning_object_category.save()
        exercise = self.static_exercise
        exercise.max_submissions = 1
        exercise.save(update_fields=['max_submissions'])

        official = Submission.objects.create(exercise=exercise, submission_time=self.today)
        official.submitters.add(self.user.userprofile)
        official.set_points(4, 10)
        official.set_ready()
        official.save()
        self.assertTrue(exercise.one_has_submissions([self.user.userprofile])[0])

        unofficial = Submission.objects.create(exercise=exercise, submission_time=self.today + timedelta(minutes=1))
        unofficial.submitters.add(self.user.userprofile)
        unofficial.set_points(10, 10)
        unofficial.set_ready()
        unofficial.save()
        unofficial.refresh_from_db()

        self.assertEqual(unofficial.status, Submission.STATUS.UNOFFICIAL)
        self.assertEqual(unofficial.unofficial_submission_type, Submission.UNOFFICAL_SUBMISSION_TYPE.LIMIT_EXCEEDED)
        self.assertEqual((unofficial.grade, unofficial.completion_points), (70, 50))
        summary = ExercisePoints.get(exercise, self.user)
        self.assertEqual(summary.submission_count, 1)
        self.assertEqual(len(summary.submissions), 2)
        self.assertEqual(summary.best_submission.id, official.pk)
        self.assertEqual((summary.official_points, summary.completion_points), (28, 20))

        self.client.force_login(self.teacher)
        response = self.client.post(unofficial.get_url('submission-approve'))
        self.assertRedirects(response, unofficial.get_inspect_url(), fetch_redirect_response=False)
        unofficial.refresh_from_db()
        self.assertEqual(unofficial.status, Submission.STATUS.READY)
        summary = ExercisePoints.get(exercise, self.user)
        self.assertEqual(summary.submission_count, 2)
        self.assertEqual(summary.best_submission.id, unofficial.pk)
        self.assertEqual((summary.official_points, summary.completion_points), (70, 50))

    def test_submission_unicode_string(self):
        self.assertEqual("1", str(self.submission))
        self.assertEqual("2", str(self.submission_with_two_submitters))
        self.assertEqual("3", str(self.late_submission))
        self.assertEqual("4", str(self.submission_when_late_allowed))
        self.assertEqual("5", str(self.late_submission_when_late_allowed))
        self.assertEqual("6", str(self.late_late_submission_when_late_allowed))

    def test_submission_status(self):
        self.assertEqual("initialized", self.submission.status)
        self.assertFalse(self.submission.is_graded)
        self.submission.set_error()
        self.assertEqual("error", self.submission.status)
        self.assertFalse(self.submission.is_graded)
        self.submission.set_waiting()
        self.assertEqual("waiting", self.submission.status)
        self.assertFalse(self.submission.is_graded)
        self.submission.set_error()
        self.assertEqual("error", self.submission.status)
        self.assertFalse(self.submission.is_graded)
        self.assertEqual(None, self.submission.grading_time)
        self.submission.set_ready()
        self.assertIsInstance(self.submission.grading_time, datetime)
        self.assertEqual("ready", self.submission.status)
        self.assertTrue(self.submission.is_graded)

    def test_submission_absolute_url(self):
        self.assertEqual(
            "/Course-Url/T-00.1000_d1/test-module/b1/submissions/1/",
            self.submission.get_absolute_url()
        )
        self.assertEqual(
            "/Course-Url/T-00.1000_d1/test-module/b1/submissions/3/",
            self.late_submission.get_absolute_url()
        )

    def test_submission_upload_dir(self):
        submitted_file1 = SubmittedFile.objects.create(
            submission=self.submission,
            param_name="testParam"
        )

        submitted_file2 = SubmittedFile.objects.create(
            submission=self.submission_with_two_submitters,
            param_name="testParam2"
        )
        self.assertEqual(
            "course_instance_1/submissions/exercise_3/users_1/submission_1/test_file_name",
            build_upload_dir_for_submission_model(submitted_file1, "test_file_name")
        )
        self.assertEqual(
            "course_instance_1/submissions/exercise_3/users_1-4/submission_2/test_file_name",
            build_upload_dir_for_submission_model(submitted_file2, "test_file_name")
        )

    def test_exercise_views(self):
        upcoming_module = CourseModule.objects.create(
            name="upcoming module",
            url="upcoming-module",
            points_to_pass=15,
            course_instance=self.course_instance,
            opening_time=self.two_days_from_now,
            closing_time=self.three_days_from_now
        )
        upcoming_static_exercise = StaticExercise.objects.create(
            name="upcoming exercise",
            course_module=upcoming_module,
            category=self.learning_object_category,
            url="sssss",
            max_points=50,
            points_to_pass=50,
            service_url="/testServiceURL",
            exercise_page_content="test_page_content",
            submission_page_content="test_submission_content"
        )
        self.submission_with_two_submitters.submitters.remove(self.user.userprofile)
        response = self.client.get(self.static_exercise.get_absolute_url())
        self.assertEqual(response.status_code, 302)

        self.client.login(username="testUser", password="testPassword")
        response = self.client.get(self.static_exercise.get_absolute_url())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["exercise"], self.static_exercise)
        response = self.client.get(upcoming_static_exercise.get_absolute_url())
        self.assertEqual(response.status_code, 403)
        response = self.client.get(self.submission.get_absolute_url())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["submission"], self.submission)
        response = self.client.get(self.submission_with_two_submitters.get_absolute_url())
        self.assertEqual(response.status_code, 403)

        self.client.login(username="staff", password="staffPassword")
        response = self.client.get(upcoming_static_exercise.get_absolute_url())
        self.assertEqual(response.status_code, 200)
        response = self.client.get(self.submission.get_absolute_url())
        self.assertEqual(response.status_code, 200)
        response = self.client.get(self.submission_with_two_submitters.get_absolute_url())
        self.assertEqual(response.status_code, 200)

        self.client.login(username="grader", password="graderPassword")
        response = self.client.get(upcoming_static_exercise.get_absolute_url())
        self.assertEqual(response.status_code, 200)
        response = self.client.get(self.submission.get_absolute_url())
        self.assertEqual(response.status_code, 200)
        response = self.client.get(self.submission_with_two_submitters.get_absolute_url())
        self.assertEqual(response.status_code, 200)

    def test_grader_callback_after_cutoff_awards_bonus_based_on_submission_time(self):
        cutoff = self.today + timedelta(hours=2)
        submitted_at = cutoff - timedelta(seconds=1)
        graded_at = cutoff + timedelta(minutes=5)
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.2
        self.course_module.early_submission_deadline = cutoff
        self.course_module.save()
        self.base_exercise.max_submissions = 0
        self.base_exercise.save(update_fields=['max_submissions'])
        self.submission.submission_time = submitted_at
        self.submission.status = Submission.STATUS.WAITING
        self.submission.save()

        url = update_url_params(
            reverse('api:submission-grader', kwargs={'version': 2, 'submission_id': self.submission.pk}),
            get_graderauth_submission_params(self.submission),
        )
        with patch.object(timezone, 'now', return_value=graded_at):
            response = APIClient().post(url, {'points': 8, 'max_points': 10, 'feedback': 'grader feedback'})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['success'])
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, Submission.STATUS.READY)
        self.assertEqual(self.submission.submission_time, submitted_at)
        self.assertEqual(self.submission.grading_time, graded_at)
        self.assertEqual(self.submission.grade, 96)
        self.assertEqual(self.submission.completion_points, 80)

    def test_automatic_regrading_uses_fresh_grader_points_and_the_original_submission_time(self):
        cutoff = self.today + timedelta(hours=4)
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.4
        self.course_module.early_submission_deadline = cutoff
        self.course_module.closing_time = cutoff + timedelta(hours=8)
        self.course_module.early_bonus_decay_steps = 4
        self.course_module.save()
        self.base_exercise.max_submissions = 0
        self.base_exercise.service_url = 'http://grader.invalid/regrade'
        self.base_exercise.save(update_fields=['max_submissions', 'service_url'])

        submitted_at = cutoff + timedelta(hours=2)
        self.submission.submission_time = submitted_at
        self.submission.set_points(8, 10)
        self.submission.set_ready()
        self.submission.save()
        self.assertEqual(self.submission.grade, 96)

        grader_response = Mock(headers={}, text=(
            '<meta name="points" content="5"><meta name="max-points" content="10">'
            '<div id="exercise">New grader feedback</div>'
        ))
        url = self.submission.get_url('submission-re-submit')
        graded_at = cutoff + timedelta(hours=9)
        self.client.force_login(self.teacher)
        with (
            patch.object(timezone, 'now', return_value=graded_at),
            patch('lib.remote_page.request_for_response', return_value=grader_response) as grader,
        ):
            for attempt in (1, 2):
                with self.subTest(attempt=attempt):
                    response = self.client.post(url)
                    self.assertRedirects(response, self.submission.get_inspect_url(), fetch_redirect_response=False)
                    self.submission.refresh_from_db()
                    self.assertEqual(self.submission.status, Submission.STATUS.READY)
                    self.assertEqual(self.submission.submission_time, submitted_at)
                    self.assertEqual(self.submission.grading_time, graded_at)
                    self.assertEqual(self.submission.applied_early_bonus, Fraction(1, 5))
                    self.assertEqual((self.submission.grade, self.submission.completion_points), (60, 50))
                    self.assertIn('New grader feedback', self.submission.feedback)
            self.assertEqual(grader.call_count, 2)

    def test_async_grading_rolls_back_grade_and_tags_if_tagging_fails(self) -> None:
        self.submission.feedback = "original feedback"
        self.submission.set_ready()
        self.submission.save()
        original_values = Submission.objects.values().get(pk=self.submission.pk)
        first_tag = SubmissionTag.objects.create(
            course_instance=self.course_instance, name="First tag", slug="first-tag",
        )
        second_tag = SubmissionTag.objects.create(
            course_instance=self.course_instance, name="Second tag", slug="second-tag",
        )
        original_create = SubmissionTagging.objects.create

        def create_tagging(submission: Submission, tag: SubmissionTag) -> SubmissionTagging:
            if tag.pk == second_tag.pk:
                raise RuntimeError("tag write failed")
            return original_create(submission=submission, tag=tag)

        request = RequestFactory().post('/callback/', {
            "points": 3,
            "max_points": self.base_exercise.max_points,
            "feedback": "new feedback",
            "grading_data": json.dumps({"submission_tags": f"{first_tag.slug},{second_tag.slug}"}),
            "notify": "yes",
        })
        with (
            patch.object(SubmissionTagging.objects, 'create', side_effect=create_tagging),
            patch('exercise.async_views.Notification.send') as notify,
            patch.object(CourseHook, 'trigger') as trigger,
            patch('exercise.submission_models.PendingSubmission.objects.is_grader_stable', return_value=False),
            patch('exercise.submission_models.retry_submissions') as retry,
            self.captureOnCommitCallbacks(execute=True),
        ):
            result = _post_async_submission(request, self.base_exercise, self.submission)

        self.assertFalse(result["success"])
        self.assertEqual(result["errors"], ["RuntimeError('tag write failed')"])
        self.assertEqual(Submission.objects.values().get(pk=self.submission.pk), original_values)
        self.assertFalse(SubmissionTagging.objects.filter(submission=self.submission).exists())
        notify.assert_not_called()
        trigger.assert_not_called()
        retry.assert_not_called()

    def test_staff_mutations_do_not_report_discarded_grading(self) -> None:
        self.client.login(username="staff", password="staffPassword")
        original_save = Submission.save

        def save_after_invalidation(stale_submission: Submission) -> None:
            invalidated_submission = Submission.objects.get(pk=stale_submission.pk)
            invalidated_submission.set_invalidated()
            original_save(invalidated_submission)
            original_save(stale_submission)

        for url_name in ('submission-inspect', 'submission-approve'):
            with self.subTest(url_name=url_name):
                if self.submission.status == Submission.STATUS.INVALIDATED:
                    self.submission.set_revalidated()
                else:
                    self.submission.set_ready()
                self.submission.feedback = "original feedback"
                self.submission.late_penalty_applied = 0.2
                self.submission.service_points = 4
                self.submission.service_max_points = 10
                self.submission.save()

                with (
                    patch.object(Submission, 'save', autospec=True, side_effect=save_after_invalidation),
                    patch('exercise.staff_views.SecurityLog.logevent') as logevent,
                    patch('exercise.staff_views.Notification.send') as notify,
                    patch('exercise.staff_views.messages.success') as success,
                ):
                    response = self.client.post(self.submission.get_url(url_name), {
                        "points": 3,
                        "mark_as_final": True,
                        "assistant_feedback": "new assistant feedback",
                        "feedback": "new feedback",
                    })

                self.assertEqual(response.status_code, 302)
                self.submission.refresh_from_db()
                self.assertEqual(self.submission.status, Submission.STATUS.INVALIDATED)
                self.assertEqual(self.submission.feedback, "original feedback")
                logevent.assert_not_called()
                notify.assert_not_called()
                success.assert_not_called()

    def test_bulk_approval_counts_only_accepted_saves(self) -> None:
        self.submission.set_ready()
        self.submission.late_penalty_applied = 0.2
        self.submission.service_points = 4
        self.submission.service_max_points = 10
        self.submission.save()
        approved_submission = Submission.objects.create(
            exercise=self.base_exercise,
            status=Submission.STATUS.READY,
            grade=2,
            late_penalty_applied=0.2,
            service_points=4,
            service_max_points=10,
        )
        approved_submission.submitters.add(self.user.userprofile)
        self.client.login(username="staff", password="staffPassword")
        original_save = Submission.save

        def save_after_invalidation(stale_submission: Submission) -> None:
            if stale_submission.pk == self.submission.pk:
                invalidated_submission = Submission.objects.get(pk=stale_submission.pk)
                invalidated_submission.set_invalidated()
                original_save(invalidated_submission)
            original_save(stale_submission)

        with (
            patch.object(Submission, 'save', autospec=True, side_effect=save_after_invalidation),
            patch('exercise.staff_views.messages.success') as success,
            patch('exercise.staff_views.ngettext', return_value="Approved {count}"),
        ):
            response = self.client.post(self.course_instance.get_url('submission-approve-module'), {
                "user_id": self.user.pk,
                "submission_id": self.submission.pk,
                "approve-scope": "single-exercise",
                "approve-type": "only-late",
            })

        self.assertEqual(response.status_code, 302)
        self.submission.refresh_from_db()
        approved_submission.refresh_from_db()
        self.assertEqual(self.submission.status, Submission.STATUS.INVALIDATED)
        self.assertEqual(self.submission.late_penalty_applied, 0.2)
        self.assertIsNone(approved_submission.late_penalty_applied)
        self.assertEqual(success.call_args.args[1], "Approved 1")

    def test_exercise_early_submission_bonus_notice(self):
        early_deadline = timezone.now() - timedelta(hours=1)
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.1
        self.course_module.early_bonus_decay_steps = 3
        self.course_module.early_submission_deadline = early_deadline
        self.course_module.closing_time = early_deadline + timedelta(hours=18)
        self.course_module.save()
        self.client.login(username="testUser", password="testPassword")

        response = self.client.get(self.static_exercise.get_absolute_url(), HTTP_X_REQUESTED_WITH="XMLHttpRequest")

        self.assertEqual(response.status_code, 200)
        response_module = response.context["module"]
        self.assertEqual(response_module.early_bonus_decay_steps, 3)
        bonus_notice = response_module.early_submission_bonus_notice
        self.assertIsNotNone(bonus_notice)
        self.assertEqual(bonus_notice["mode"], "stepped")
        self.assertNotContains(response, "10% more points are available")
        self.assertRegex(
            response.content.decode(),
            r"Current early submission bonus: 6[,.]7% until",
        )
        self.assertAlmostEqual(bonus_notice["percentage"], 100 * 0.1 * (2 / 3))
        self.assertEqual(bonus_notice["end_deadline"], early_deadline + timedelta(hours=6))

        # Standalone exercise page sidebar also renders the current early bonus notice.
        standalone = self.client.get(self.static_exercise.get_absolute_url())
        self.assertEqual(standalone.status_code, 200)
        self.assertRegex(
            standalone.content.decode(),
            r"Current early submission bonus: 6[,.]7% until",
        )

        # Crossing the final bonus boundary during rendering must not fall back to the full-bonus banner.
        just_before_expiry = early_deadline + timedelta(hours=12) - timedelta(microseconds=1)
        at_expiry = early_deadline + timedelta(hours=12)
        orig_tier = CourseModule.get_early_submission_bonus_tier
        tier_calls = 0

        def advancing_tier(module_self, _at_time):
            nonlocal tier_calls
            tier_calls += 1
            return orig_tier(module_self, just_before_expiry if tier_calls == 1 else at_expiry)

        with patch.object(CourseModule, 'get_early_submission_bonus_tier', autospec=True, side_effect=advancing_tier):
            boundary = self.client.get(
                self.static_exercise.get_absolute_url(),
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        self.assertEqual(boundary.status_code, 200)
        self.assertEqual(tier_calls, 1)
        self.assertNotContains(boundary, "10% more points are available")
        self.assertRegex(boundary.content.decode(), r"Current early submission bonus: 3[,.]3% until")

    def test_exercise_linear_early_submission_bonus_notice(self):
        current_time = timezone.now()
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.1
        self.course_module.early_bonus_decay_steps = 0
        self.course_module.early_submission_deadline = current_time - timedelta(hours=1)
        self.course_module.closing_time = current_time + timedelta(hours=2)
        self.course_module.save()
        self.client.force_login(self.user)

        with patch('course.models.timezone.now', return_value=current_time):
            response = self.client.get(
                self.static_exercise.get_absolute_url(),
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )

        self.assertEqual(response.status_code, 200)
        self.assertRegex(
            response.content.decode(),
            r"The early bonus is currently 6[,.]7%. It will decay linearly to 0%",
        )
        self.assertNotContains(response, "Current early submission bonus:")
        self.assertNotContains(response, "10% more points are available")

        # Tiny positive bonus near the end of linear decay must not display as 0,0%.
        near_end = self.course_module.closing_time - timedelta(seconds=10)
        with patch('course.models.timezone.now', return_value=near_end):
            tiny_response = self.client.get(
                self.static_exercise.get_absolute_url(),
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        self.assertEqual(tiny_response.status_code, 200)
        self.assertRegex(
            tiny_response.content.decode(),
            r"The early bonus is currently &lt;0[,.]1%. It will decay linearly to 0%",
        )

    def test_exercise_current_bonus_step_hidden_when_full_bonus_is_available(self):
        early_deadline = timezone.now() + timedelta(hours=1)
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_bonus_decay_steps = 6
        self.course_module.early_submission_deadline = early_deadline
        self.course_module.closing_time = early_deadline + timedelta(hours=18)
        category = self.static_exercise.category
        category.confirm_the_level = True
        category.save(update_fields=['confirm_the_level'])
        self.client.force_login(self.user)

        for rate, language, notice in (
            (0.29, 'en', '29% more points are available'),
            (0.025, 'en', '2,5% more points are available'),
            (0.025, 'fi', '2,5% enemm\u00e4n pisteit\u00e4'),
        ):
            with self.subTest(rate=rate, language=language), translation.override(language):
                self.course_module.early_submission_bonus = rate
                self.course_module.save()
                response = self.client.get(
                    self.static_exercise.get_absolute_url(),
                    {'hl': language},
                    HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers['Content-Language'], language)
                bonus_notice = response.context["module"].early_submission_bonus_notice
                self.assertIsNotNone(bonus_notice)
                self.assertEqual(bonus_notice["mode"], "full")
                self.assertContains(response, notice)

    def test_exercise_early_submission_bonus_not_shown_when_unavailable(self):
        self.client.force_login(self.user)

        # No bonus after the early deadline (1 step): unavailable immediately.
        # Linear decay (0) is available until the module deadline, so it is
        # covered by the other tests; here only the immediate-unavailable
        # mode is relevant.
        for decay_steps, hours_after_early_deadline in ((1, 1),):
            with self.subTest(decay_steps=decay_steps):
                early_deadline = timezone.now() - timedelta(hours=hours_after_early_deadline)
                self.course_module.early_submission_bonus_in_use = True
                self.course_module.early_submission_bonus = 0.1
                self.course_module.early_bonus_decay_steps = decay_steps
                self.course_module.early_submission_deadline = early_deadline
                self.course_module.closing_time = early_deadline + timedelta(hours=18)
                self.course_module.save()

                response = self.client.get(
                    self.static_exercise.get_absolute_url(),
                    HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                )

                self.assertEqual(response.status_code, 200)
                self.assertIsNone(response.context["module"].early_submission_bonus_notice)
                self.assertNotContains(response, "10% more points are available")
                self.assertNotContains(response, "Current early submission bonus:")

    def test_exercise_staff_views(self) -> None:
        self.other_instance = CourseInstance.objects.create(
            instance_name="Another",
            starting_time=self.today,
            ending_time=self.tomorrow,
            course=self.course,
            url="another"
        )
        assessment_data = {
            "points": 0,
            "mark_as_final": False,
            "assistant_feedback": "",
            "feedback": "",
        }
        self.other_instance.add_assistant(self.grader.userprofile)
        list_submissions_url = self.base_exercise.get_submission_list_url()
        inspect_submission_url = self.submission.get_url('submission-inspect')
        response = self.client.get(list_submissions_url)
        self.assertEqual(response.status_code, 302)

        self.client.login(username="testUser", password="testPassword")
        response = self.client.get(list_submissions_url)
        self.assertEqual(response.status_code, 403)
        response = self.client.get(inspect_submission_url)
        self.assertEqual(response.status_code, 403)
        response = self.client.post(inspect_submission_url, assessment_data)
        self.assertEqual(response.status_code, 403)

        self.client.login(username="staff", password="staffPassword")
        response = self.client.get(list_submissions_url)
        self.assertEqual(response.status_code, 200)
        response = self.client.get(inspect_submission_url)
        self.assertEqual(response.status_code, 200)
        response = self.client.post(inspect_submission_url, assessment_data)
        self.assertEqual(response.status_code, 302)

        self.client.login(username="grader", password="graderPassword")
        response = self.client.get(list_submissions_url)
        self.assertEqual(response.status_code, 200)
        response = self.client.get(inspect_submission_url)
        self.assertEqual(response.status_code, 200)
        with self.assertLogs('django.request', level='WARNING'):
            response = self.client.post(inspect_submission_url, assessment_data)
        self.assertEqual(response.status_code, 403)

        self.base_exercise.allow_assistant_grading = True
        self.base_exercise.save()
        response = self.client.post(inspect_submission_url, assessment_data)
        self.assertEqual(response.status_code, 302)

        self.course_instance.clear_assistants()
        response = self.client.get(list_submissions_url)
        self.assertEqual(response.status_code, 403)

    def test_manual_assessment_uses_original_time_and_excludes_bonus_from_input(self) -> None:
        deadline = timezone.now() - timedelta(hours=1)
        original_submission_time = deadline - timedelta(seconds=1)
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.2
        self.course_module.early_submission_deadline = deadline
        self.course_module.closing_time = deadline + timedelta(days=2)
        self.course_module.save()

        self.submission.submission_time = original_submission_time
        self.submission.set_points(100, 100, no_penalties=True)
        self.submission.set_ready()
        self.submission.grading_time = deadline + timedelta(seconds=1)
        self.submission.save()
        self.assertEqual(self.submission.grade, 120)

        self.client.login(username="staff", password="staffPassword")
        inspect_submission_url = self.submission.get_url('submission-inspect')
        response = self.client.get(inspect_submission_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["form"]["points"].value(), 100)
        self.assertContains(response, "This submission has a 20% early submission bonus.")
        points_tooltip = response.context["form"].fields["points"].widget.attrs["title"]
        self.assertEqual(points_tooltip, "This will <em>override</em> grader points!")

        self.course_module.early_submission_bonus_in_use = False
        self.course_module.save()
        response = self.client.post(inspect_submission_url, {
            "points": 50,
            "mark_as_final": False,
            "assistant_feedback": "",
            "feedback": "",
        })
        self.assertEqual(response.status_code, 302)
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.grade, 60)
        self.assertEqual(self.submission.early_submission_bonus_applied, 0.2)
        self.assertEqual(self.submission.submission_time, original_submission_time)

        response = self.client.get(inspect_submission_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['form']['points'].value(), 50)
        self.assertContains(response, 'This submission has a 20% early submission bonus.')
        response = self.client.post(inspect_submission_url, {
            'points': 50,
            'mark_as_final': False,
            'assistant_feedback': '',
            'feedback': 'Updated feedback',
        })
        self.assertEqual(response.status_code, 302)
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.grade, 60)
        self.assertEqual(self.submission.feedback, 'Updated feedback')

        # Tiny positive bonus (<0.05%) must not render as "0%" in the assessment tooltip.
        self.submission.early_submission_bonus_applied = 0.0002
        self.submission.save(update_fields=['early_submission_bonus_applied'])
        tiny_response = self.client.get(inspect_submission_url)
        self.assertEqual(tiny_response.status_code, 200)
        self.assertRegex(
            tiny_response.content.decode(),
            r"This submission has a &lt;0[,.]1% early submission bonus\.",
        )

    def test_manual_regrade_uses_the_exact_saved_taper_rate(self):
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.1
        self.course_module.early_submission_deadline = self.today + timedelta(hours=6)
        self.course_module.early_bonus_decay_steps = 3
        self.course_module.save()

        self.submission.submission_time = self.today + timedelta(hours=13)
        self.submission.set_points(14, 100)
        self.submission.set_ready()
        self.submission.save()
        self.course_module.early_submission_bonus_in_use = False
        self.course_module.save()

        self.client.force_login(self.teacher)
        response = self.client.post(self.submission.get_url('submission-inspect'), {'points': 15})

        self.assertEqual(response.status_code, 302)
        self.submission.refresh_from_db()
        # 15 with a 1/30 bonus is exactly 15.5, which rounds to 16. The displayed
        # float rate loses enough precision that recomputing from it rounds to 15.
        self.assertEqual(self.submission.applied_early_bonus, Fraction(1, 30))
        self.assertEqual(self.submission.grade, 16)
        self.assertEqual(self.submission.completion_points, 15)

    def test_manual_assessment_shows_pending_early_bonus_for_ungraded_submission(self) -> None:
        deadline = timezone.now() - timedelta(hours=1)
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.2
        self.course_module.early_submission_deadline = deadline
        self.course_module.closing_time = deadline + timedelta(days=2)
        self.course_module.save()

        self.submission.status = Submission.STATUS.WAITING
        self.submission.grade = 0
        self.submission.base_grade = None
        self.submission.early_submission_bonus_applied = None
        self.submission.submission_time = deadline - timedelta(seconds=1)
        self.submission.save()

        self.client.login(username="staff", password="staffPassword")
        inspect_submission_url = self.submission.get_url('submission-inspect')
        response = self.client.get(inspect_submission_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This submission has a 20% early submission bonus.")
        self.assertEqual(
            response.context["form"].fields["points"].widget.attrs["title"],
            "This will <em>override</em> grader points!",
        )

    def test_set_points_skips_early_bonus_when_exercise_does_not_support_it(self) -> None:
        deadline = timezone.now() + timedelta(hours=1)
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.2
        self.course_module.early_submission_deadline = deadline
        self.course_module.closing_time = deadline + timedelta(days=1)
        self.course_module.save()

        lti_service = LTIService.objects.create(
            url='http://localhost:8080/lti-no-bonus',
            consumer_key='key',
            consumer_secret='secret',
            menu_label='lti-no-bonus',
        )
        lti_exercise = LTIExercise.objects.create(
            name='External LTI exercise',
            url='external-lti-no-bonus',
            course_module=self.course_module,
            category=self.learning_object_category,
            lti_service=lti_service,
            aplus_get_and_post=False,
            max_points=100,
        )
        self.assertFalse(lti_exercise.supports_early_submission_bonus)

        lti_submission = Submission.objects.create(
            exercise=lti_exercise,
            submission_time=deadline - timedelta(minutes=1),
        )
        lti_submission.submitters.add(self.user.userprofile)
        self.assertEqual(lti_submission.effective_early_submission_bonus_percentage, 0)
        lti_submission.set_points(100, 100, no_penalties=True)
        lti_submission.set_ready()
        lti_submission.save()

        self.assertEqual(lti_submission.grade, 100)
        self.assertEqual(lti_submission.completion_points, 100)
        self.assertIsNone(lti_submission.early_submission_bonus_applied)

        # Even if a staff member manually assesses a non-supporting exercise,
        # no early bonus should be advertised or applied.
        self.client.login(username="staff", password="staffPassword")
        response = self.client.get(lti_submission.get_url('submission-inspect'))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "early submission bonus")
        self.assertEqual(
            response.context["form"].fields["points"].widget.attrs["title"],
            "Possible penalties are not applied - the points are set as given. "
            "This will <em>override</em> grader points!",
        )

    def test_manual_assessment_preserves_grade_without_early_bonus(self) -> None:
        self.client.login(username="staff", password="staffPassword")
        inspect_submission_url = self.submission.get_url('submission-inspect')

        for service_points, service_max_points, grade, late_penalty in (
            (100, 100, 80, 0.2),
            (0, 0, 71, None),
        ):
            with self.subTest(late_penalty=late_penalty):
                self.submission.service_points = service_points
                self.submission.service_max_points = service_max_points
                self.submission.grade = grade
                self.submission.late_penalty_applied = late_penalty
                self.submission.save()

                response = self.client.get(inspect_submission_url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["form"]["points"].value(), grade)

                response = self.client.post(inspect_submission_url, {
                    "points": grade,
                    "mark_as_final": False,
                    "assistant_feedback": "",
                    "feedback": "Updated feedback",
                })
                self.assertEqual(response.status_code, 302)
                self.submission.refresh_from_db()
                self.assertEqual(self.submission.grade, grade)
                self.assertEqual(self.submission.late_penalty_applied, late_penalty)
                self.assertEqual(self.submission.service_points, service_points)
                self.assertEqual(self.submission.service_max_points, service_max_points)
                self.assertEqual(self.submission.feedback, "Updated feedback")

    def test_manual_assessment_can_reduce_extra_credit(self) -> None:
        self.submission.set_points(120, 100, no_penalties=True, allow_extra_credit=True)
        self.submission.save()
        self.client.login(username='staff', password='staffPassword')
        url = self.submission.get_url('submission-inspect')

        response = self.client.get(url)
        self.assertEqual(response.context['form']['points'].value(), 120)
        self.assertEqual(response.context['form']['points'].field.widget.attrs['max'], 120)

        for points, status, grade in ((120, 302, 120), (110, 200, 120), (100, 302, 100)):
            with self.subTest(points=points):
                response = self.client.post(url, {'points': points, 'feedback': 'Updated feedback'})
                self.assertEqual(response.status_code, status)
                self.submission.refresh_from_db()
                self.assertEqual(self.submission.grade, grade)
                self.assertEqual(self.submission.feedback, 'Updated feedback')

    def test_manual_assessment_initial_zero_points_records_early_bonus(self) -> None:
        deadline = timezone.now() - timedelta(hours=1)
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.2
        self.course_module.early_submission_deadline = deadline
        self.course_module.closing_time = deadline + timedelta(days=2)
        self.course_module.save()

        self.submission.status = Submission.STATUS.WAITING
        self.submission.grade = 0
        self.submission.base_grade = None
        self.submission.early_submission_bonus_applied = None
        self.submission.submission_time = deadline - timedelta(seconds=1)
        self.submission.save()

        self.client.login(username='staff', password='staffPassword')
        url = self.submission.get_url('submission-inspect')
        response = self.client.post(url, {
            'points': 0,
            'mark_as_final': False,
            'assistant_feedback': 'Initial review',
            'feedback': '',
        })
        self.assertEqual(response.status_code, 302)
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, Submission.STATUS.READY)
        self.assertEqual(self.submission.early_submission_bonus_applied, 0.2)

        self.course_module.early_submission_bonus_in_use = False
        self.course_module.save()
        response = self.client.post(url, {
            'points': 80,
            'mark_as_final': False,
            'assistant_feedback': 'Raised points',
            'feedback': '',
        })
        self.assertEqual(response.status_code, 302)
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.grade, 96)
        self.assertEqual(self.submission.early_submission_bonus_applied, 0.2)

    def test_manual_assessment_of_a_waiting_submission_uses_its_original_taper_tier(self):
        cutoff = self.today + timedelta(hours=4)
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.4
        self.course_module.early_submission_deadline = cutoff
        self.course_module.closing_time = cutoff + timedelta(hours=8)
        self.course_module.early_bonus_decay_steps = 4
        self.course_module.save()
        self.submission.submission_time = cutoff + timedelta(hours=1)
        self.submission.status = Submission.STATUS.WAITING
        self.submission.save()
        self.assertIsNone(self.submission.early_submission_bonus_applied)

        self.client.force_login(self.teacher)
        assessed_at = cutoff + timedelta(hours=9)
        with patch.object(timezone, 'now', return_value=assessed_at):
            response = self.client.post(self.submission.get_url('submission-inspect'), {'points': 80})

        self.assertEqual(response.status_code, 302)
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, Submission.STATUS.READY)
        self.assertEqual(self.submission.applied_early_bonus, Fraction(3, 10))
        self.assertEqual((self.submission.grade, self.submission.completion_points), (104, 80))

    def test_approve_penalized_submission_preserves_original_bonus_state(self) -> None:
        deadline = self.today + timedelta(hours=6)
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.2
        self.course_module.early_submission_deadline = deadline
        self.course_module.late_submissions_allowed = True
        self.course_module.late_submission_deadline = self.tomorrow + timedelta(days=1)
        self.course_module.late_submission_penalty = 0.5
        self.course_module.save()

        # Early unofficial (limit exceeded) submission keeps its stored bonus even after bonus is disabled.
        early_unofficial = Submission.objects.create(exercise=self.base_exercise)
        early_unofficial.submitters.add(self.user.userprofile)
        early_unofficial.submission_time = self.today
        early_unofficial.set_points(80, 100)
        early_unofficial.status = Submission.STATUS.UNOFFICIAL
        early_unofficial.unofficial_submission_type = Submission.UNOFFICAL_SUBMISSION_TYPE.LIMIT_EXCEEDED
        early_unofficial.save()
        self.assertEqual(early_unofficial.early_submission_bonus_applied, 0.2)

        self.course_module.early_submission_bonus_in_use = False
        self.course_module.save()
        early_unofficial.approve_penalized_submission()
        early_unofficial.save()
        early_unofficial.refresh_from_db()
        self.assertEqual(early_unofficial.status, Submission.STATUS.READY)
        self.assertEqual(early_unofficial.grade, 96)
        self.assertEqual(early_unofficial.early_submission_bonus_applied, 0.2)

        # Late submission with no stored bonus must not receive a bonus if the early deadline is later moved forward.
        late_submission = Submission.objects.create(exercise=self.base_exercise)
        late_submission.submitters.add(self.user.userprofile)
        late_submission.submission_time = self.tomorrow + timedelta(hours=1)
        late_submission.set_points(80, 100)
        late_submission.set_ready()
        late_submission.save()
        self.assertEqual(late_submission.grade, 40)
        self.assertIsNone(late_submission.early_submission_bonus_applied)

        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_deadline = self.tomorrow + timedelta(hours=12)
        self.course_module.closing_time = self.tomorrow + timedelta(days=2)
        self.course_module.save()
        late_submission.approve_penalized_submission()
        late_submission.save()
        late_submission.refresh_from_db()
        self.assertEqual(late_submission.grade, 80)
        self.assertIsNone(late_submission.early_submission_bonus_applied)

    def test_approval_preserves_exact_taper_rounding_without_a_penalty(self) -> None:
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.1
        self.course_module.early_submission_deadline = self.today + timedelta(hours=6)
        self.course_module.early_bonus_decay_steps = 3
        self.course_module.save()

        self.submission.submission_time = self.today + timedelta(hours=13)
        self.submission.set_points(15, 100)
        self.submission.status = Submission.STATUS.UNOFFICIAL
        self.submission.save()
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.grade, 16)

        self.submission.approve_penalized_submission()
        self.submission.save()
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, Submission.STATUS.READY)
        self.assertEqual(self.submission.grade, 16)
        self.assertEqual(self.submission.completion_points, 15)

    def test_post_grading_effects_wait_for_commit(self) -> None:
        for status in (Submission.STATUS.READY, Submission.STATUS.UNOFFICIAL):
            with (
                self.subTest(status=status),
                patch.object(CourseHook, 'trigger') as trigger,
                patch('exercise.submission_models.PendingSubmission.objects.is_grader_stable', return_value=False),
                patch('exercise.submission_models.retry_submissions') as retry,
            ):
                with self.captureOnCommitCallbacks(execute=True):
                    with transaction.atomic():
                        self.submission.status = status
                        self.submission.set_ready()
                        trigger.assert_not_called()
                        retry.assert_not_called()
                        self.submission.save()
                        trigger.assert_not_called()
                        retry.assert_not_called()

                trigger.assert_called_once_with({
                    "submission_id": self.submission.pk,
                    "exercise_id": self.base_exercise.pk,
                    "course_id": self.course_instance.pk,
                    "site": settings.BASE_URL,
                })
                retry.assert_called_once_with()
                self.assertEqual(self.submission.status, status)

                with self.captureOnCommitCallbacks(execute=True):
                    self.submission.save()
                trigger.assert_called_once()
                retry.assert_called_once()

    def test_post_grading_effects_skip_invalidation_before_commit(self) -> None:
        with (
            patch.object(CourseHook, 'trigger') as trigger,
            patch('exercise.submission_models.PendingSubmission.objects.is_grader_stable', return_value=False),
            patch('exercise.submission_models.retry_submissions') as retry,
            self.captureOnCommitCallbacks(execute=True),
        ):
            with transaction.atomic():
                self.submission.set_ready()
                self.submission.save()
                self.submission.set_invalidated()
                self.submission.save()

        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, Submission.STATUS.INVALIDATED)
        trigger.assert_not_called()
        retry.assert_not_called()

    def test_partial_save_without_status_is_not_discarded(self) -> None:
        self.submission.feedback = "original feedback"
        self.submission.set_ready()
        self.submission.save()
        stale_submission = Submission.objects.get(pk=self.submission.pk)
        self.submission.set_invalidated()
        self.submission.save()

        stale_submission.feedback = "partial feedback"
        stale_submission.save(update_fields=['feedback'])
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, Submission.STATUS.INVALIDATED)
        self.assertEqual(self.submission.feedback, "partial feedback")

        stale_submission.set_ready()
        stale_submission.save(update_fields=['status'])
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, Submission.STATUS.INVALIDATED)

    def test_admin_blocks_status_changes_to_and_from_invalidated(self) -> None:
        form_class = admin.site._registry[Submission].get_form(RequestFactory().get('/'), self.submission)
        statuses = Submission.STATUS
        for previous, new, allowed in (
            (statuses.READY, statuses.INVALIDATED, False),
            (statuses.INVALIDATED, statuses.READY, False),
            (statuses.INVALIDATED, statuses.ERROR, False),
            (statuses.INVALIDATED, statuses.INVALIDATED, True),
            (statuses.READY, statuses.ERROR, True),
        ):
            with self.subTest(previous=previous, new=new):
                self.submission.status = previous
                form = form_class(instance=self.submission)
                form.cleaned_data = {'status': new}
                if allowed:
                    self.assertEqual(form.clean_status(), new)
                else:
                    with self.assertRaises(ValidationError):
                        form.clean_status()

    def test_grader_callback_for_invalidated_submission_is_a_conflict(self) -> None:
        url = update_url_params(
            reverse('api:submission-grader', kwargs={'version': 2, 'submission_id': self.submission.id}),
            get_graderauth_submission_params(self.submission),
        )
        result = {"points": 3, "max_points": 10, "feedback": "grader feedback"}

        response = APIClient().post(url, result)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])

        self.submission.refresh_from_db()
        self.submission.set_ready(approve_unofficial=True)
        self.submission.set_invalidated()
        self.submission.save()
        response = APIClient().post(url, {**result, "feedback": "late feedback"})

        self.assertEqual(response.status_code, 409)
        self.assertFalse(response.data["success"])
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, Submission.STATUS.INVALIDATED)
        self.assertEqual(self.submission.feedback, "grader feedback")

    def test_inspect_view_ignores_invalidated_final_submission(self) -> None:
        self.submission.force_exercise_points = True
        self.submission.set_ready()
        self.submission.save()
        other_submission = Submission.objects.create(
            exercise=self.base_exercise, status=Submission.STATUS.READY, grade=5,
        )
        other_submission.submitters.add(self.user.userprofile)
        inspect_url = other_submission.get_url('submission-inspect')
        self.client.login(username="staff", password="staffPassword")

        self.assertTrue(self.client.get(inspect_url).context['not_final'])

        self.submission.set_invalidated()
        self.submission.save()
        self.assertFalse(self.client.get(inspect_url).context['not_final'])

        self.submission.set_revalidated()
        self.submission.save()
        self.assertTrue(self.client.get(inspect_url).context['not_final'])

    def test_stale_grading_save_does_not_revive_invalidated_submission(self) -> None:
        self.submission.feedback = "original feedback"
        self.submission.set_ready()
        self.submission.save()
        stale_submission = Submission.objects.get(pk=self.submission.pk)

        self.submission.set_invalidated()
        self.submission.save()

        with (
            patch.object(CourseHook, 'trigger') as trigger,
            patch('exercise.submission_models.PendingSubmission.objects.is_grader_stable', return_value=False),
            patch('exercise.submission_models.retry_submissions') as retry,
            self.captureOnCommitCallbacks(execute=True),
            self.assertLogs('aplus.exercise', level='INFO') as logs,
        ):
            stale_submission.feedback = "stale grading feedback"
            stale_submission.set_ready()
            stale_submission.save()

        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, Submission.STATUS.INVALIDATED)
        self.assertEqual(self.submission.feedback, "original feedback")
        self.assertIn("Discarded a stale save", logs.output[0])
        trigger.assert_not_called()
        retry.assert_not_called()

    def test_stale_invalidated_save_does_not_undo_revalidation(self) -> None:
        self.submission.feedback = "original feedback"
        self.submission.set_ready()
        self.submission.save()
        self.submission.set_invalidated()
        self.submission.save()
        stale_submission = Submission.objects.get(pk=self.submission.pk)

        self.submission.set_revalidated()
        self.submission.save()

        stale_submission.feedback = "stale aggregate feedback"
        stale_submission.save()

        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, Submission.STATUS.READY)
        self.assertEqual(self.submission.feedback, "original feedback")

    def test_stale_invalidated_save_preserves_revalidated_pending_grading(self) -> None:
        self.submission.set_ready()
        self.submission.save()
        self.submission.set_invalidated()
        self.submission.save()

        current_submission = Submission.objects.get(pk=self.submission.pk)
        current_submission.set_revalidated()
        current_submission.save()
        current_submission.set_waiting()
        current_submission.save()
        pending, _created = PendingSubmission.objects.get_or_create(submission=current_submission)

        self.submission.save()

        current_submission.refresh_from_db()
        self.assertEqual(current_submission.status, Submission.STATUS.WAITING)
        self.assertTrue(PendingSubmission.objects.filter(pk=pending.pk).exists())

    def test_collection_regrades_bonus_free_completion_without_a_grade_change(self) -> None:
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.25
        self.course_module.early_submission_deadline = self.today + (self.tomorrow - self.today) / 2
        self.course_module.save()
        source_category = LearningObjectCategory.objects.create(
            name='Collection source', course_instance=self.course_module.course_instance,
        )
        source_exercise = StaticExercise.objects.create(
            name='Source exercise', url='collection-source', course_module=self.course_module,
            category=source_category, max_points=100,
        )
        collection = ExerciseCollection.objects.create(
            name='Exercise collection', url='exercise-collection', course_module=self.course_module,
            category=self.hidden_learning_object_category, target_category=source_category,
            max_points=50, max_submissions=1,
        )
        source = Submission.objects.create(exercise=source_exercise, submission_time=self.today)
        source.submitters.add(self.user.userprofile)
        source.set_points(80, 100, no_penalties=True)
        source.set_ready()
        source.save()

        submission = Submission.objects.get(exercise=collection)
        self.assertEqual(submission.grade, 50)
        self.assertEqual(submission.completion_points, 40)

        submission.set_points(50, 50, no_penalties=True, early_bonus=0)
        submission.save()
        collection.check_submission(self.user)
        submission.refresh_from_db()
        self.assertEqual(submission.grade, 50)
        self.assertEqual(submission.completion_points, 40)
        self.assertIsNone(submission.base_grade)

        source.submission_time = self.course_module.early_submission_deadline
        source.set_points(100, 100, no_penalties=True)
        source.save()
        submission.refresh_from_db()
        self.assertEqual(submission.grade, 50)
        self.assertEqual(submission.completion_points, 50)

    def test_collection_masks_unrevealed_completion_and_hides_early_bonus_notice(self) -> None:
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.2
        self.course_module.early_submission_deadline = timezone.now() + timedelta(hours=1)
        self.course_module.closing_time = timezone.now() + timedelta(days=1)
        self.course_module.save()
        feedback_rule = RevealRule.objects.create(
            trigger=RevealRule.TRIGGER.MANUAL,
            currently_revealed=False,
        )
        source_category = LearningObjectCategory.objects.create(
            name='Unrevealed collection source', course_instance=self.course_module.course_instance,
        )
        source_exercise = StaticExercise.objects.create(
            name='Hidden source exercise', url='hidden-collection-source',
            course_module=self.course_module, category=source_category,
            max_points=100, submission_feedback_reveal_rule=feedback_rule,
        )
        collection = ExerciseCollection.objects.create(
            name='Exercise collection', url='hidden-exercise-collection',
            course_module=self.course_module, category=self.hidden_learning_object_category,
            target_category=source_category, max_points=50, max_submissions=1,
        )
        source = Submission.objects.create(exercise=source_exercise)
        source.submitters.add(self.user.userprofile)
        source.set_points(100, 100, no_penalties=True)
        source.set_ready()
        source.save()

        submission = Submission.objects.get(exercise=collection)
        self.assertEqual((submission.grade, submission.completion_points), (0, 0))

        feedback_rule.currently_revealed = True
        feedback_rule.save(update_fields=['currently_revealed'])
        collection.check_submission(self.user)
        submission.refresh_from_db()
        self.assertEqual((submission.grade, submission.completion_points), (60, 50))

        # Unofficial submissions in the target category must not contribute
        # points to the collection total.
        unofficial_category = LearningObjectCategory.objects.create(
            name='Unofficial collection source',
            course_instance=self.course_module.course_instance,
            accept_unofficial_submits=True,
        )
        unofficial_exercise = StaticExercise.objects.create(
            name='Unofficial source exercise',
            url='unofficial-collection-source',
            course_module=self.course_module,
            category=unofficial_category,
            max_points=100,
        )
        unofficial_collection = ExerciseCollection.objects.create(
            name='Unofficial exercise collection',
            url='unofficial-exercise-collection',
            course_module=self.course_module,
            category=self.hidden_learning_object_category,
            target_category=unofficial_category,
            max_points=50,
            max_submissions=1,
        )
        unofficial_source = Submission.objects.create(
            exercise=unofficial_exercise,
            status=Submission.STATUS.UNOFFICIAL,
            grade=100,
            completion_grade=100,
        )
        unofficial_source.submitters.add(self.user.userprofile)
        unofficial_collection.check_submission(self.user)
        unofficial_collection_sub = Submission.objects.get(exercise=unofficial_collection)
        self.assertEqual((unofficial_collection_sub.grade, unofficial_collection_sub.completion_points), (0, 0))

        self.assertFalse(collection.supports_early_submission_bonus)
        self.client.force_login(self.user)
        with (
            translation.override('en'),
            patch('exercise.views.ExerciseView._load_exercisecollection', return_value={}),
        ):
            response = self.client.get(
                collection.get_absolute_url(), {'hl': 'en'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            )
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(response.context['module'].early_submission_bonus_notice)
        self.assertNotContains(response, '20% more points are available')

    def test_invalidated_collection_grading_is_frozen_until_revalidation(self) -> None:
        collection = ExerciseCollection.objects.create(
            name="Exercise collection",
            url="exercise-collection",
            course_module=self.course_module,
            category=self.hidden_learning_object_category,
            target_category=self.learning_object_category,
            max_points=10,
            max_submissions=1,
        )
        submission = Submission.objects.create(
            exercise=collection,
            status=Submission.STATUS.READY,
            grade=4,
            grading_time=self.yesterday,
            grading_data={"source": "original"},
            feedback="original feedback",
        )
        submission.submitters.add(self.user.userprofile)
        submission.set_invalidated()
        submission.save()
        original_values = Submission.objects.values().get(pk=submission.pk)

        with (
            patch.object(ExerciseCollection, '_get_point_totals', return_value=(8, 7)),
            patch.object(ExerciseCollection, '_generate_grading_data', return_value=(
                {"source": "updated"}, "updated feedback",
            )),
        ):
            for forced in (False, True):
                with self.subTest(forced=forced):
                    collection.check_submission(self.user, forced=forced)
                    self.assertEqual(Submission.objects.values().get(pk=submission.pk), original_values)

            submission.set_revalidated()
            submission.save()
            collection.check_submission(self.user)

        submission.refresh_from_db()
        self.assertEqual(Submission.objects.filter(exercise=collection).count(), 1)
        self.assertEqual(submission.status, Submission.STATUS.READY)
        self.assertEqual(submission.grade, 8)
        self.assertEqual(submission.completion_points, 7)
        self.assertEqual(submission.grading_data, {"source": "updated"})
        self.assertEqual(submission.feedback, "updated feedback")

    def test_invalidated_submission_can_be_saved_without_revalidation(self) -> None:
        self.submission.set_ready()
        self.submission.save()
        self.submission.set_invalidated()
        self.submission.save()

        self.submission.feedback = "updated aggregate feedback"
        self.submission.save()

        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, Submission.STATUS.INVALIDATED)
        self.assertEqual(self.submission.feedback, "updated aggregate feedback")

    def test_assistants_cannot_mutate_invalidated_submissions(self) -> None:
        self.base_exercise.allow_assistant_grading = True
        self.base_exercise.save()
        self.submission.feedback = "original feedback"
        self.submission.late_penalty_applied = 0.2
        self.submission.set_ready()
        self.submission.save()
        self.submission.set_invalidated()
        self.submission.save()
        self.assertFalse(self.submission.is_approvable)

        self.client.login(username="grader", password="graderPassword")
        for url_name in ('submission-inspect', 'submission-approve', 'submission-re-submit'):
            with self.subTest(url_name=url_name):
                response = self.client.post(self.submission.get_url(url_name), {
                    "points": 3,
                    "feedback": "replacement feedback",
                    "assistant_feedback": "replacement assistant feedback",
                })
                self.assertEqual(response.status_code, 302)
                self.submission.refresh_from_db()
                self.assertEqual(self.submission.status, Submission.STATUS.INVALIDATED)
                self.assertEqual(self.submission.feedback, "original feedback")

        api_client = APIClient()
        api_client.force_authenticate(user=self.grader)
        response = api_client.post(reverse(
            'api:submission-re-submit', kwargs={'version': 2, 'submission_id': self.submission.id},
        ))
        self.assertEqual(response.status_code, 409)
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, Submission.STATUS.INVALIDATED)

    def test_submission_invalidate_view(self):
        invalidate_submission_url = self.submission.get_url('submission-invalidate')
        revalidate_submission_url = self.submission.get_url('submission-revalidate')
        self.submission.feedback = "grader feedback"
        self.submission.assistant_feedback = "assistant feedback"
        self.submission.grading_data = {"source": "grader"}
        self.submission.set_points(7, 10, no_penalties=True)
        self.submission.set_ready()
        self.submission.force_exercise_points = True
        self.submission.save()

        self.client.login(username="testUser", password="testPassword")
        response = self.client.post(invalidate_submission_url)
        self.assertEqual(response.status_code, 403)

        self.client.login(username="grader", password="graderPassword")
        response = self.client.post(invalidate_submission_url)
        self.assertEqual(response.status_code, 403)

        self.client.login(username="staff", password="staffPassword")
        response = self.client.post(invalidate_submission_url)
        self.assertEqual(response.status_code, 302)

        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, Submission.STATUS.INVALIDATED)
        self.assertTrue(self.submission.force_exercise_points)
        self.assertEqual(self.submission.feedback, "grader feedback")
        self.assertEqual(self.submission.assistant_feedback, "assistant feedback")
        self.assertEqual(self.submission.grading_data, {"source": "grader"})

        response = self.client.post(invalidate_submission_url)
        self.assertEqual(response.status_code, 302)
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, Submission.STATUS.INVALIDATED)

        response = self.client.post(self.submission.get_url('submission-re-submit'))
        self.assertEqual(response.status_code, 302)
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, Submission.STATUS.INVALIDATED)

        response = self.client.post(self.submission.get_url('submission-inspect'), {
            "points": 3,
            "feedback": "new feedback",
            "assistant_feedback": "new assistant feedback",
        })
        self.assertEqual(response.status_code, 302)
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, Submission.STATUS.INVALIDATED)
        self.assertEqual(self.submission.feedback, "grader feedback")

        self.client.login(username="grader", password="graderPassword")
        response = self.client.post(revalidate_submission_url)
        self.assertEqual(response.status_code, 403)

        self.client.login(username="staff", password="staffPassword")
        response = self.client.post(revalidate_submission_url)
        self.assertEqual(response.status_code, 302)
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, Submission.STATUS.READY)
        self.assertTrue(self.submission.force_exercise_points)

        self.submission.set_error()
        self.submission.save()
        response = self.client.post(invalidate_submission_url)
        self.assertEqual(response.status_code, 302)
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, Submission.STATUS.ERROR)

    @override_settings(SECURE_CONTENT_TYPE_NOSNIFF=False)
    def test_uploading_and_viewing_file(self):
        exercise = BaseExercise.objects.create(
            order=4,
            name="test exercise 4",
            course_module=self.course_module,
            category=self.learning_object_category,
            url="bbb",
            max_points=50,
            points_to_pass=50,
            max_submissions=0,
            service_url="http://grader.invalid/testServiceURL",
        )

        self.course_instance.enroll_student(self.user)
        self.client.login(username="testUser", password="testPassword")

        png_data = (
            b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x05\x00\x00\x00\x05\x08\x02\x00\x00\x00\x02\r'
            b'\xb1\xb2\x00\x00\x00\x01sRGB\x00\xae\xce\x1c\xe9\x00\x00\x00\x15IDAT\x08\xd7c`\xc0\n\xfe\xff'
            b'\xff\x8f\xce\xc1"\x84\x05\x00\x00\xde\x7f\x0b\xf5<|+\x98\x00\x00\x00\x00IEND\xaeB`\x82'
        )
        text_data = 'print("Tekijät ja Hyyppö")'.encode()
        html_data = b'<!doctype html><script>document.title="executed"</script>'
        cases = [
            ("png", "test.png", png_data, "image/png", False),
            ("jpeg", "test.jpg", b'\xff\xd8\xfftest', "image/jpeg", False),
            ("gif87", "test.gif", b'GIF87atest', "image/gif", False),
            ("gif89", "test.gif", b'GIF89atest', "image/gif", False),
            ("webp", "test.webp", b'RIFF\x04\x00\x00\x00WEBPtest', "image/webp", False),
            ("pdf", "test.pdf", b'%PDF-1.7\nexample', "application/pdf", False),
            ("text", "test.py", text_data, 'text/plain; charset="UTF-8"', False),
            ("html_text", "test.html", html_data, 'text/plain; charset="UTF-8"', False),
            ("html_binary", "test.html", html_data + b'\x00', "application/octet-stream", True),
            ("fake_png", "test.png", html_data, 'text/plain; charset="UTF-8"', False),
            ("fake_jpeg", "test.jpg", html_data + b'\x00', "application/octet-stream", True),
            ("fake_pdf", "test.pdf", html_data, "application/octet-stream", True),
            ("svg", "test.svg", b'<svg><script>document.title="executed"</script></svg>',
                'text/plain; charset="UTF-8"', False),
            ("svg_binary", "test.svg", b'<svg></svg>\x00', "application/octet-stream", True),
            ("binary", "test.bin", b'\x00\x01\x02', "application/octet-stream", True),
            ("polyglot_png", "test.png", b'\x89PNG\r\n\x1a\n' + html_data, "image/png", False),
            ("polyglot_pdf", "test.pdf", b'%PDF-1.7\n' + html_data, "application/pdf", False),
            ("renamed_png", "test.html", png_data, "image/png", False),
        ]
        uploads = {
            key: SimpleUploadedFile(name, data)
            for key, name, data, _, _ in cases
        }

        with patch(
            'exercise.exercise_models.load_feedback_page',
            autospec=True,
            return_value=ExercisePage(exercise),
        ):
            response = self.client.post(exercise.get_absolute_url(), {"key": "value", **uploads})
        self.assertEqual(response.status_code, 302)

        sub = self.user.userprofile.submissions.get(exercise=exercise.id)

        self.assertEqual(sub.submission_data[0], ["key", "value"])
        self.assertEqual(sub.files.count(), len(cases))
        files = {file.param_name: file for file in sub.files.all()}

        response = self.client.get(files["png"].get_absolute_url())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/png")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")

        self.client.force_login(self.teacher)

        for key, _, data, content_type, attachment in cases:
            with self.subTest(key=key):
                file = files[key]
                response = self.client.get(file.get_absolute_url())
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response["Content-Type"], content_type)
                self.assertEqual(response["X-Content-Type-Options"], "nosniff")
                self.assertEqual(response.content, data)
                if attachment:
                    self.assertTrue(response["Content-Disposition"].startswith("attachment; filename="))
                else:
                    self.assertNotIn("Content-Disposition", response)
                    self.assertEqual(response["Content-Security-Policy"], "sandbox; default-src 'none'")
                if content_type.startswith(("image/", "application/pdf")):
                    self.assertTrue(file.is_passed())

        for key in ("png", "pdf", "text", "fake_pdf"):
            with self.subTest(download=key):
                response = self.client.get(files[key].get_absolute_url() + "?download=1")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response["Content-Type"], "application/octet-stream")
                self.assertEqual(response["X-Content-Type-Options"], "nosniff")
                self.assertTrue(response["Content-Disposition"].startswith("attachment; filename="))
                self.assertEqual(response.content, next(case[2] for case in cases if case[0] == key))

        with patch('exercise.views.SubmittedFileView.get_model_answer_file_data', return_value='model answer'):
            response = self.client.get(files["text"].get_absolute_url() + "?compare_to=model")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], 'text/plain; charset="UTF-8"')
        self.assertIn(b'model answer', response.content)
        self.assertIn(text_data, response.content)

        exercise.delete()

    def test_can_show_model_solutions(self):
        course_module_with_late_submissions_open = CourseModule.objects.create(
            name="test module late open",
            url="test-module-late-open",
            points_to_pass=50,
            course_instance=self.course_instance,
            opening_time=self.yesterday - timedelta(days=1),
            closing_time=self.yesterday,
            late_submissions_allowed=True,
            late_submission_deadline=self.tomorrow,
            late_submission_penalty=0.4,
        )
        course_module_with_late_submissions_closed = CourseModule.objects.create(
            name="test module late closed",
            url="test-module-late-closed",
            points_to_pass=50,
            course_instance=self.course_instance,
            opening_time=self.yesterday - timedelta(days=1),
            closing_time=self.yesterday,
            late_submissions_allowed=True,
            late_submission_deadline=self.today - timedelta(hours=1),
            late_submission_penalty=0.4,
        )
        base_exercise_with_late_open = BaseExercise.objects.create(
            name="test exercise late open",
            course_module=course_module_with_late_submissions_open,
            category=self.learning_object_category,
            url="blateopen",
            max_submissions=5,
        )
        base_exercise_with_late_closed = BaseExercise.objects.create(
            name="test exercise late closed",
            course_module=course_module_with_late_submissions_closed,
            category=self.learning_object_category,
            url="blateclosed",
            max_submissions=5,
        )

        self.assertFalse(self.base_exercise.can_show_model_solutions_to_student(self.user)) # module is open
        self.assertTrue(self.old_base_exercise.can_show_model_solutions_to_student(self.user)) # module is closed
        self.assertFalse(
            self.base_exercise_with_late_submission_allowed.can_show_model_solutions_to_student(self.user)
        ) # module is open
        self.assertFalse(base_exercise_with_late_open.can_show_model_solutions_to_student(self.user))
        self.assertTrue(base_exercise_with_late_closed.can_show_model_solutions_to_student(self.user))

        # The user has submitted alone and has no deadline extension.
        self.assertEqual(self.old_base_exercise.get_submissions_for_student(self.user.userprofile).count(), 0)
        submission1 = Submission.objects.create(
            exercise=self.old_base_exercise,
        )
        submission1.submitters.add(self.user.userprofile)
        self.assertTrue(self.old_base_exercise.can_show_model_solutions_to_student(self.user)) # module is closed
        # Add a deadline extension that is still active.
        deadline_rule_deviation_old_base_exercise = DeadlineRuleDeviation.objects.create(
            exercise=self.old_base_exercise,
            submitter=self.user.userprofile,
            granter=self.teacher.userprofile,
            extra_seconds=24*60*60, # One day
        )
        self.assertFalse(self.old_base_exercise.can_show_model_solutions_to_student(self.user))
        # Change the deadline extension so that it is not active anymore.
        self.old_course_module.closing_time = self.today - timedelta(hours=2)
        self.old_course_module.save()
        deadline_rule_deviation_old_base_exercise.delete()
        deadline_rule_deviation_old_base_exercise = DeadlineRuleDeviation.objects.create(
            exercise=self.old_base_exercise,
            submitter=self.user.userprofile,
            granter=self.teacher.userprofile,
            extra_seconds=10*60,
        )
        self.assertTrue(self.old_base_exercise.can_show_model_solutions_to_student(self.user))

        # Group submission
        submission2 = Submission.objects.create(
            exercise=base_exercise_with_late_closed,
        )
        submission2.submitters.add(self.user.userprofile, self.user2.userprofile)
        self.assertTrue(base_exercise_with_late_closed.can_show_model_solutions_to_student(self.user))
        self.assertTrue(base_exercise_with_late_closed.can_show_model_solutions_to_student(self.user2))
        # Add a deadline extension to one group member. It affects all group members.
        # Note: deadline deviations are relative to the module closing time, not the late submission deadline.
        deadline_rule_deviation_ex_late_closed = DeadlineRuleDeviation.objects.create(
            exercise=base_exercise_with_late_closed,
            submitter=self.user.userprofile,
            granter=self.teacher.userprofile,
            extra_seconds=2*24*60*60, # Two days
        )
        self.assertFalse(base_exercise_with_late_closed.can_show_model_solutions_to_student(self.user))
        self.assertFalse(base_exercise_with_late_closed.can_show_model_solutions_to_student(self.user2))
        # Change the deadline extension so that it is not active anymore.
        deadline_rule_deviation_ex_late_closed.delete()
        deadline_rule_deviation_ex_late_closed = DeadlineRuleDeviation.objects.create(
            exercise=base_exercise_with_late_closed,
            submitter=self.user.userprofile,
            granter=self.teacher.userprofile,
            extra_seconds=10*60,
        )
        self.assertTrue(base_exercise_with_late_closed.can_show_model_solutions_to_student(self.user))
        self.assertTrue(base_exercise_with_late_closed.can_show_model_solutions_to_student(self.user2))

    def test_can_be_shown_as_module_model_solution(self):
        chapter = CourseChapter.objects.create(
            name="test course chapter",
            course_module=self.course_module,
            category=self.learning_object_category,
            url="c1",
        )
        deadline_deviation_old_base_exercise = DeadlineRuleDeviation.objects.create(
            exercise=self.old_base_exercise,
            submitter=self.user.userprofile,
            granter=self.teacher.userprofile,
            extra_seconds=24*60*60, # One day
        )
        reveal_rule = RevealRule.objects.create(
            trigger=RevealRule.TRIGGER.DEADLINE,
        )
        self.old_course_module.model_answer = chapter
        self.old_course_module.model_answer_reveal_rule = reveal_rule
        self.old_course_module.save()
        self.base_exercise.parent = chapter
        self.base_exercise.save()
        self.static_exercise.parent = self.base_exercise
        self.static_exercise.save()
        # Chapter is model answer to a closed module with a deadline extension
        self.assertFalse(chapter.can_be_shown_as_module_model_solution(self.user))
        # Unrevealed chapter's child
        self.assertFalse(self.base_exercise.can_be_shown_as_module_model_solution(self.user))
        # Unrevealed chapter's grandchild
        self.assertFalse(self.static_exercise.can_be_shown_as_module_model_solution(self.user))
        self.assertTrue(chapter.can_be_shown_as_module_model_solution(self.user2))

        deadline_deviation_old_base_exercise.extra_seconds = 0
        deadline_deviation_old_base_exercise.save()
        self.assertTrue(chapter.can_be_shown_as_module_model_solution(self.user))
        self.assertTrue(self.base_exercise.can_be_shown_as_module_model_solution(self.user))
        self.assertTrue(self.static_exercise.can_be_shown_as_module_model_solution(self.user))

        self.course_instance.ending_time = self.today - timedelta(days=2)
        self.course_instance.lifesupport_time = self.yesterday
        self.course_instance.save()
        # Model answer chapters not visible after lifesupport time
        self.assertFalse(chapter.can_be_shown_as_module_model_solution(self.user))
        self.assertFalse(self.base_exercise.can_be_shown_as_module_model_solution(self.user2))

    def test_reveal_rule(self):
        reveal_rule = RevealRule.objects.create(
            trigger=RevealRule.TRIGGER.MANUAL,
        )

        reveal_state = ExerciseRevealState(self.base_exercise, self.user)
        old_reveal_state = ExerciseRevealState(self.old_base_exercise, self.user)

        self.assertFalse(reveal_rule.is_revealed(reveal_state))
        reveal_rule.currently_revealed = True
        self.assertTrue(reveal_rule.is_revealed(reveal_state))

        reveal_rule.currently_revealed = False
        reveal_rule.trigger = RevealRule.TRIGGER.IMMEDIATE
        self.assertTrue(reveal_rule.is_revealed(reveal_state))

        reveal_rule.trigger = RevealRule.TRIGGER.TIME
        self.assertFalse(reveal_rule.is_revealed(reveal_state))
        reveal_rule.time = self.today
        self.assertTrue(reveal_rule.is_revealed(reveal_state))
        reveal_rule.time = self.tomorrow
        self.assertFalse(reveal_rule.is_revealed(reveal_state))

        # Test deadline with no deviations
        for trigger in [
            RevealRule.TRIGGER.DEADLINE,
            RevealRule.TRIGGER.DEADLINE_ALL,
            RevealRule.TRIGGER.DEADLINE_OR_FULL_POINTS
        ]:
            reveal_rule.trigger = trigger
            self.assertFalse(reveal_rule.is_revealed(reveal_state))
            self.assertEqual(reveal_rule.get_reveal_time(reveal_state), self.tomorrow)
            self.assertTrue(reveal_rule.is_revealed(old_reveal_state))
            self.assertEqual(reveal_rule.get_reveal_time(old_reveal_state), self.today)
            reveal_rule.delay_minutes = 30
            self.assertFalse(reveal_rule.is_revealed(old_reveal_state))
            self.assertEqual(reveal_rule.get_reveal_time(old_reveal_state), self.today + timedelta(minutes=30))
            reveal_rule.delay_minutes = 0

        # Test deadline with deviations
        deadline_rule_deviation_old_base_exercise = DeadlineRuleDeviation.objects.create(
            exercise=self.old_base_exercise,
            submitter=self.user.userprofile,
            granter=self.teacher.userprofile,
            extra_seconds=30*60,
        )
        old_reveal_state_deviation = ExerciseRevealState(self.old_base_exercise, self.user)
        user2_old_reveal_state_deviation = ExerciseRevealState(self.old_base_exercise, self.user2)

        for trigger in [
            RevealRule.TRIGGER.DEADLINE,
            RevealRule.TRIGGER.DEADLINE_OR_FULL_POINTS
        ]:
            reveal_rule.trigger = trigger
            self.assertFalse(reveal_rule.is_revealed(old_reveal_state_deviation))
            self.assertEqual(
                reveal_rule.get_reveal_time(old_reveal_state_deviation),
                self.today + timedelta(minutes=30)
            )
            self.assertTrue(reveal_rule.is_revealed(user2_old_reveal_state_deviation))
            self.assertEqual(reveal_rule.get_reveal_time(user2_old_reveal_state_deviation), self.today)

        reveal_rule.trigger = RevealRule.TRIGGER.DEADLINE_ALL
        self.assertFalse(reveal_rule.is_revealed(user2_old_reveal_state_deviation))
        self.assertEqual(
            reveal_rule.get_reveal_time(user2_old_reveal_state_deviation),
            self.today + timedelta(minutes=30)
        )

        deadline_rule_deviation_old_base_exercise.delete()

    def test_reveal_rule_max_submissions(self):
        reveal_rule = RevealRule.objects.create(
            trigger=RevealRule.TRIGGER.MANUAL,
        )

        completion_test_base_exercise = BaseExercise.objects.create(
            name="completion test exercise",
            course_module=self.course_module,
            category=self.learning_object_category,
            url="bcompletion",
            max_submissions=2,
            max_points=10,
        )

        reveal_rule.trigger = RevealRule.TRIGGER.COMPLETION
        self.assertFalse(reveal_rule.is_revealed(ExerciseRevealState(completion_test_base_exercise, self.user)))
        submission = Submission.objects.create(
            exercise=completion_test_base_exercise,
            status=Submission.STATUS.READY,
            grade=0,
        )
        submission.submitters.add(self.user.userprofile)
        self.assertFalse(reveal_rule.is_revealed(ExerciseRevealState(completion_test_base_exercise, self.user)))
        submission.set_invalidated()
        submission.save()
        reveal_state = ExerciseRevealState(completion_test_base_exercise, self.user)
        self.assertEqual(reveal_state.get_submissions(), 1)
        self.assertFalse(reveal_rule.is_revealed(reveal_state))
        submission2 = Submission.objects.create(
            exercise=completion_test_base_exercise,
            status=Submission.STATUS.READY,
            grade=0,
        )
        submission2.submitters.add(self.user.userprofile)
        self.assertTrue(reveal_rule.is_revealed(ExerciseRevealState(completion_test_base_exercise, self.user)))
        submission2.set_invalidated()
        submission2.save()
        reveal_state = ExerciseRevealState(completion_test_base_exercise, self.user)
        self.assertTrue(reveal_rule.is_revealed(reveal_state))
        self.assertEqual(reveal_state.get_submissions(), 2)
        self.assertEqual(reveal_state.cache.submission_count, 2)
        self.assertFalse(completion_test_base_exercise.one_has_submissions([self.user.userprofile])[0])

        submission.set_revalidated()
        submission.save()
        self.assertTrue(reveal_rule.is_revealed(ExerciseRevealState(completion_test_base_exercise, self.user)))
        submission.delete()
        submission2.delete()

    def test_reveal_rule_full_points(self):
        reveal_rule = RevealRule.objects.create(
            trigger=RevealRule.TRIGGER.MANUAL,
        )

        completion_test_base_exercise = BaseExercise.objects.create(
            name="completion test exercise",
            course_module=self.course_module,
            category=self.learning_object_category,
            url="bcompletion",
            max_submissions=2,
            max_points=10,
        )

        for trigger in [
            RevealRule.TRIGGER.COMPLETION,
            RevealRule.TRIGGER.DEADLINE_OR_FULL_POINTS
        ]:
            if trigger == RevealRule.TRIGGER.DEADLINE_OR_FULL_POINTS:
                # The deadline cant be passed for DEADLINE_OR_FULL_POINTS or the points are always revealed
                self.course_module.closing_time=self.tomorrow
                self.course_module.save()

            else:
                # The deadline is purposefully passed for COMPLETION trigger to make sure that it doesn't cause the
                # points to be revealed
                self.course_module.closing_time=self.yesterday
                self.course_module.save()
            reveal_rule.trigger = trigger
            reveal_rule.save()
            self.assertFalse(reveal_rule.is_revealed(ExerciseRevealState(completion_test_base_exercise, self.user)))
            self.assertFalse(reveal_rule.is_revealed(ExerciseRevealState(completion_test_base_exercise, self.user2)))
            submission = Submission.objects.create(
                exercise=completion_test_base_exercise,
                status=Submission.STATUS.READY,
                grade=10,
            )
            submission.submitters.add(self.user.userprofile)
            self.assertTrue(reveal_rule.is_revealed(ExerciseRevealState(completion_test_base_exercise, self.user)))
            self.assertFalse(reveal_rule.is_revealed(ExerciseRevealState(completion_test_base_exercise, self.user2)))
            submission.submitters.add(self.user2.userprofile)
            self.assertTrue(reveal_rule.is_revealed(ExerciseRevealState(completion_test_base_exercise, self.user)))
            self.assertTrue(reveal_rule.is_revealed(ExerciseRevealState(completion_test_base_exercise, self.user2)))
            submission.set_invalidated()
            submission.save()
            self.assertFalse(reveal_rule.is_revealed(ExerciseRevealState(completion_test_base_exercise, self.user)))
            self.assertFalse(reveal_rule.is_revealed(ExerciseRevealState(completion_test_base_exercise, self.user2)))
            submission.set_revalidated()
            submission.save()
            self.assertTrue(reveal_rule.is_revealed(ExerciseRevealState(completion_test_base_exercise, self.user)))
            self.assertTrue(reveal_rule.is_revealed(ExerciseRevealState(completion_test_base_exercise, self.user2)))
            submission.delete()

        completion_test_base_exercise.delete()

    def test_reveal_rules_ignore_early_submission_bonus(self):
        deadline = self.today + (self.tomorrow - self.today) / 2
        module = CourseModule.objects.create(
            course_instance=self.course_instance,
            name='Bonus reveal module',
            url='bonus-reveal',
            opening_time=self.yesterday,
            closing_time=self.tomorrow,
            early_submission_bonus_in_use=True,
            early_submission_bonus=0.2,
            early_submission_deadline=deadline,
        )
        first_exercise, second_exercise = (
            BaseExercise.objects.create(
                name=name,
                url=name,
                course_module=module,
                category=self.learning_object_category,
                max_points=100,
                max_submissions=0,
            )
            for name in ('first', 'second')
        )
        first_submission, second_submission = (
            Submission.objects.create(exercise=exercise, status=Submission.STATUS.READY)
            for exercise in (first_exercise, second_exercise)
        )
        first_submission.submitters.add(self.user.userprofile)
        second_submission.submitters.add(self.user.userprofile)
        first_submission.submission_time = self.today
        second_submission.submission_time = deadline
        second_submission.set_points(80, 100, no_penalties=True)
        second_submission.save()
        feedback_rule = RevealRule.objects.create(trigger=RevealRule.TRIGGER.MANUAL, currently_revealed=True)
        second_exercise.submission_feedback_reveal_rule = feedback_rule
        second_exercise.save(update_fields=['submission_feedback_reveal_rule'])

        for trigger in (RevealRule.TRIGGER.COMPLETION, RevealRule.TRIGGER.DEADLINE_OR_FULL_POINTS):
            with self.subTest(trigger=trigger):
                rule = RevealRule(trigger=trigger)

                first_submission.set_points(85, 100, no_penalties=True)
                first_submission.save()
                self.assertEqual(first_submission.grade, 102)
                self.assertFalse(rule.is_revealed(ExerciseRevealState(first_exercise, self.user), self.today))

                first_submission.set_points(100, 100, no_penalties=True)
                first_submission.save()
                self.assertEqual(first_submission.grade, 120)
                self.assertTrue(rule.is_revealed(ExerciseRevealState(first_exercise, self.user), self.today))
                self.assertFalse(rule.is_revealed(ModuleRevealState(module, self.user), self.today))

                second_submission.set_points(100, 100, no_penalties=True)
                second_submission.save()
                self.assertTrue(rule.is_revealed(ModuleRevealState(module, self.user), self.today))

                feedback_rule.currently_revealed = False
                feedback_rule.save(update_fields=['currently_revealed'])
                self.assertFalse(rule.is_revealed(ModuleRevealState(module, self.user), self.today))

                feedback_rule.currently_revealed = True
                feedback_rule.save(update_fields=['currently_revealed'])
                second_submission.set_points(80, 100, no_penalties=True)
                second_submission.save()

    def test_module_reveal_state(self):
        course_module_chapter = CourseChapter.objects.create(
            name="test course chapter",
            course_module=self.course_module,
            category=self.learning_object_category,
            url="c1",
        )
        optional_exercise = BaseExercise.objects.create(
            order=4,
            name="test exercise 4",
            course_module=self.course_module,
            category=self.learning_object_category,
            url="b4",
            max_submissions=0,
            max_points=1,
        )
        self.base_exercise.parent = course_module_chapter
        self.base_exercise.max_points = 5
        # max submissions 1
        self.base_exercise.save()
        self.static_exercise.parent = course_module_chapter
        self.static_exercise.max_submissions = 2
        # max points 50
        self.static_exercise.save()
        self.exercise_with_attachment.max_submissions = 1
        # max points 50
        self.exercise_with_attachment.save()

        DeadlineRuleDeviation.objects.create(
            exercise=self.old_base_exercise,
            submitter=self.user.userprofile,
            granter=self.teacher.userprofile,
            extra_seconds=3*24*60*60, # Three days
        ) # this should have not effect on the module reveal state

        user_reveal_state = ModuleRevealState(self.course_module, self.user)
        self.assertEqual(len(user_reveal_state.exercises), 4)
        self.assertEqual(user_reveal_state.get_deadline(), self.two_days_from_now) # User has a deadline deviation
        user2_reveal_state = ModuleRevealState(self.course_module, self.user2)
        self.assertEqual(user2_reveal_state.get_deadline(), self.tomorrow) # User2 has no deadline deviation
        self.assertEqual(user2_reveal_state.get_latest_deadline(), self.two_days_from_now)
        self.assertEqual(user_reveal_state.get_latest_deadline(), self.two_days_from_now)

        user_reveal_state_with_late_submissions = ModuleRevealState(
            self.course_module_with_late_submissions_allowed, self.user
        )
        self.assertEqual(user_reveal_state_with_late_submissions.get_deadline(), self.two_days_from_now)

        Submission.objects.all().delete()
        for submission_data in [
            {
                'exercise': self.base_exercise,
                'grade': 5,
                'status': Submission.STATUS.READY,
            },
            {
                'exercise': optional_exercise,
                'grade': 1,
                'status': Submission.STATUS.READY,
            }, # Should have no effect on submission count, since max_submissions is 0
            {
                'exercise': self.static_exercise,
                'grade': 10,
                'status': Submission.STATUS.READY,
            },
            {
                'exercise': self.static_exercise,
                'grade': 40,
                'status': Submission.STATUS.READY,
            },
            {
                'exercise': self.static_exercise,
                'grade': 50,
                'status': Submission.STATUS.UNOFFICIAL,
            }, # Should have no effect
            {
                'exercise': self.old_base_exercise,
                'grade': 10,
                'status': Submission.STATUS.READY,
            }, # Should have no effect
        ]:
            submission = Submission.objects.create(**submission_data)
            submission.submitters.add(self.user.userprofile)

        user_reveal_state = ModuleRevealState(self.course_module, self.user)
        self.assertEqual(user_reveal_state.get_points(), 46)
        self.assertEqual(user_reveal_state.get_max_points(), 106)
        self.assertEqual(user_reveal_state.get_submissions(), 3)
        self.assertEqual(user_reveal_state.get_max_submissions(), 4)

        reveal_rule = RevealRule.objects.create(trigger=RevealRule.TRIGGER.COMPLETION)
        final_submission = Submission.objects.create(
            exercise=self.exercise_with_attachment,
            grade=0,
            status=Submission.STATUS.READY,
        )
        final_submission.submitters.add(self.user.userprofile)
        self.assertTrue(reveal_rule.is_revealed(ModuleRevealState(self.course_module, self.user)))

        final_submission.set_invalidated()
        final_submission.save()
        user_reveal_state = ModuleRevealState(self.course_module, self.user)
        self.assertEqual(user_reveal_state.get_submissions(), 4)
        self.assertTrue(reveal_rule.is_revealed(user_reveal_state))

        final_submission.set_revalidated()
        final_submission.save()
        self.assertTrue(reveal_rule.is_revealed(ModuleRevealState(self.course_module, self.user)))

    def test_reveal_states_ignore_unofficial_unconfirmed_hidden_and_confirm_level_points(self) -> None:
        unofficial_cat = LearningObjectCategory.objects.create(
            name='Unofficial reveal category',
            course_instance=self.course_instance,
            accept_unofficial_submits=True,
        )
        confirm_cat = LearningObjectCategory.objects.create(
            name='Confirm level reveal category',
            course_instance=self.course_instance,
            confirm_the_level=True,
            points_to_pass=10,
        )
        module = CourseModule.objects.create(
            course_instance=self.course_instance,
            name='Reveal edge cases module',
            url='reveal-edge-cases',
            opening_time=self.yesterday,
            closing_time=self.tomorrow,
        )
        unofficial_ex = BaseExercise.objects.create(
            name='Unofficial exercise',
            url='reveal-unofficial-ex',
            course_module=module,
            category=unofficial_cat,
            max_points=50,
            max_submissions=1,
        )
        confirm_ex = BaseExercise.objects.create(
            name='Confirm level exercise',
            url='reveal-confirm-ex',
            course_module=module,
            category=confirm_cat,
            max_points=50,
            max_submissions=1,
        )
        hidden_ex = BaseExercise.objects.create(
            name='Hidden exercise',
            url='reveal-hidden-ex',
            course_module=module,
            category=self.learning_object_category,
            status=LearningObject.STATUS.HIDDEN,
            max_points=50,
            max_submissions=1,
        )
        unconfirmed_ex = BaseExercise.objects.create(
            name='Unconfirmed exercise',
            url='reveal-unconfirmed-ex',
            course_module=module,
            category=self.learning_object_category,
            max_points=50,
            max_submissions=1,
        )

        # Submit full points to unofficial, hidden, and unconfirmed exercises,
        # while confirm_ex has 0 points so module children remain unconfirmed.
        for ex, status, grade in (
            (unofficial_ex, Submission.STATUS.UNOFFICIAL, 50),
            (confirm_ex, Submission.STATUS.READY, 0),
            (hidden_ex, Submission.STATUS.READY, 50),
            (unconfirmed_ex, Submission.STATUS.READY, 50),
        ):
            sub = Submission.objects.create(
                exercise=ex,
                status=status,
                grade=grade,
                completion_grade=grade,
            )
            sub.submitters.add(self.user.userprofile)

        self.assertEqual(ExerciseRevealState(unofficial_ex, self.user).get_points(), 0)
        self.assertEqual(ModuleRevealState(module, self.user).get_points(), 0)

        # Once confirm_ex passes, confirm_ex itself still does not count toward
        # ModuleRevealState.get_points(), while unconfirmed_ex (50) now counts.
        confirm_sub = Submission.objects.get(exercise=confirm_ex)
        confirm_sub.grade = 50
        confirm_sub.completion_grade = 50
        confirm_sub.save(update_fields=['grade', 'completion_grade'])
        self.assertEqual(ModuleRevealState(module, self.user).get_points(), 50)

    def test_annotate_submitter_points(self):
        points_test_base_exercise_1 = BaseExercise.objects.create(
            name="points test base exercise 1",
            course_module=self.course_module,
            category=self.learning_object_category,
            url="bsubmitterpoints1",
            max_submissions=3,
            max_points=10,
            grading_mode=BaseExercise.GRADING_MODE.BEST,
        )
        points_test_base_exercise_2 = BaseExercise.objects.create(
            name="points test base exercise 2",
            course_module=self.course_module,
            category=self.learning_object_category,
            url="bsubmitterpoints2",
            max_submissions=3,
            max_points=10,
            grading_mode=BaseExercise.GRADING_MODE.LAST,
        )

        # Create test submissions, so that the final points:
        # - for user 1 exercise 1 should be 5
        # - for user 1 exercise 2 should be 6
        # - for user 2 exercise 1 should be 0
        # - for user 2 exercise 2 should be 1
        for submission_data in [
            {
                'exercise': points_test_base_exercise_1,
                'grade': 5,
                'status': Submission.STATUS.READY,
                'force_exercise_points': False
            },
            {
                'exercise': points_test_base_exercise_1,
                'grade': 10,
                'status': Submission.STATUS.REJECTED,
                'force_exercise_points': False
            },
            {
                'exercise': points_test_base_exercise_1,
                'grade': 1,
                'status': Submission.STATUS.READY,
                'force_exercise_points': False
            },
            {
                'exercise': points_test_base_exercise_2,
                'grade': 6,
                'status': Submission.STATUS.READY,
                'force_exercise_points': True
            },
            {
                'exercise': points_test_base_exercise_2,
                'grade': 10,
                'status': Submission.STATUS.READY,
                'force_exercise_points': False
            },
            {
                'exercise': points_test_base_exercise_2,
                'grade': 0,
                'status': Submission.STATUS.READY,
                'force_exercise_points': False
            },
        ]:
            submission = Submission.objects.create(**submission_data)
            submission.submitters.add(self.user.userprofile)
        for submission_data in [
            {
                'exercise': points_test_base_exercise_1,
                'grade': 1,
                'status': Submission.STATUS.INITIALIZED,
                'force_exercise_points': False
            },
            {
                'exercise': points_test_base_exercise_1,
                'grade': 1,
                'status': Submission.STATUS.INITIALIZED,
                'force_exercise_points': False
            },
            {
                'exercise': points_test_base_exercise_1,
                'grade': 1,
                'status': Submission.STATUS.INITIALIZED,
                'force_exercise_points': False
            },
            {
                'exercise': points_test_base_exercise_2,
                'grade': 2,
                'status': Submission.STATUS.READY,
                'force_exercise_points': False
            },
            {
                'exercise': points_test_base_exercise_2,
                'grade': 1,
                'status': Submission.STATUS.READY,
                'force_exercise_points': False
            },
            {
                'exercise': points_test_base_exercise_2,
                'grade': 0,
                'status': Submission.STATUS.UNOFFICIAL,
                'force_exercise_points': False
            },
        ]:
            submission = Submission.objects.create(**submission_data)
            submission.submitters.add(self.user2.userprofile)

        points_rows = (
            Submission.objects
            .filter(exercise__in=(points_test_base_exercise_1, points_test_base_exercise_2))
            .values('submitters__user_id', 'exercise_id')
            .annotate_submitter_points('total')
            .order_by()
        )

        # There should be 4 rows (2 users * 2 exercises)
        self.assertEqual(len(points_rows), 4)

        # Collect the results into a dict and test that they match the expected
        # values. This also checks that all expected results were returned,
        # otherwise a KeyError is raised.
        points_dict = {}
        for row in points_rows:
            points_dict[(row['submitters__user_id'], row['exercise_id'])] = row['total']
        self.assertEqual(points_dict[(self.user.id, points_test_base_exercise_1.id)], 5)
        self.assertEqual(points_dict[(self.user.id, points_test_base_exercise_2.id)], 6)
        self.assertEqual(points_dict[(self.user2.id, points_test_base_exercise_1.id)], 0)
        self.assertEqual(points_dict[(self.user2.id, points_test_base_exercise_2.id)], 1)

        # Test with one exercise and submitter, and include_unofficial=True.
        points_rows_unofficial = (
            Submission.objects
            .filter(exercise=points_test_base_exercise_2, submitters=self.user2.userprofile)
            .values('submitters__user_id', 'exercise_id')
            .annotate_submitter_points('total', include_unofficial=True)
            .order_by()
        )
        self.assertEqual(len(points_rows_unofficial), 1)
        self.assertEqual(points_rows_unofficial[0]['total'], 0)

        # Test with no revealed exercises (all points should be 0).
        points_rows_unrevealed = (
            Submission.objects
            .filter(exercise__in=(points_test_base_exercise_1, points_test_base_exercise_2))
            .values('submitters__user_id', 'exercise_id')
            .annotate_submitter_points('total', revealed_ids=())
            .order_by()
        )
        self.assertEqual(len(points_rows_unrevealed), 4)
        for row in points_rows_unrevealed:
            self.assertEqual(row['total'], 0)

        points_test_base_exercise_1.delete()
        points_test_base_exercise_2.delete()

    def test_annotate_points_ignore_invalidated_final_submission(self) -> None:
        exercise = BaseExercise.objects.create(
            name="final points exercise",
            course_module=self.course_module,
            category=self.learning_object_category,
            url="bfinalpoints",
            max_submissions=3,
            max_points=10,
            grading_mode=BaseExercise.GRADING_MODE.BEST,
        )
        final_submission = Submission.objects.create(
            exercise=exercise, grade=2, status=Submission.STATUS.READY, force_exercise_points=True,
        )
        best_submission = Submission.objects.create(exercise=exercise, grade=8, status=Submission.STATUS.READY)
        for submission in (final_submission, best_submission):
            submission.submitters.add(self.user.userprofile)
        annotators = ('annotate_submitter_points', 'annotate_best_submitter_points')

        def totals() -> list[int]:
            return [
                getattr(
                    Submission.objects.filter(exercise=exercise).values('submitters__user_id', 'exercise_id'),
                    annotator,
                )('total').order_by()[0]['total']
                for annotator in annotators
            ]

        self.assertEqual(totals(), [2, 2])
        final_submission.set_invalidated()
        final_submission.save()
        self.assertEqual(totals(), [8, 8])
        final_submission.set_revalidated()
        final_submission.save()
        self.assertEqual(totals(), [2, 2])

    def test_submission_draft(self):
        # Initial state, there are no drafts
        draft1 = self.base_exercise.get_submission_draft(self.user.userprofile)
        self.assertIsNone(draft1)
        draft2 = self.base_exercise.get_submission_draft(self.user2.userprofile)
        self.assertIsNone(draft2)

        # User 1 creates a draft
        self.base_exercise.set_submission_draft(self.user.userprofile, [["key", "value1"]])
        self.assertEqual(len(self.base_exercise.submission_drafts.all()), 1)
        draft1 = self.base_exercise.get_submission_draft(self.user.userprofile)
        self.assertEqual(draft1.submission_data, [["key", "value1"]])
        draft2 = self.base_exercise.get_submission_draft(self.user2.userprofile)
        self.assertIsNone(draft2)

        # User 2 creates a draft
        self.base_exercise.set_submission_draft(self.user2.userprofile, [["key", "value2"]])
        self.assertEqual(len(self.base_exercise.submission_drafts.all()), 2)
        draft1 = self.base_exercise.get_submission_draft(self.user.userprofile)
        self.assertEqual(draft1.submission_data, [["key", "value1"]])
        draft2 = self.base_exercise.get_submission_draft(self.user2.userprofile)
        self.assertEqual(draft2.submission_data, [["key", "value2"]])

        # User 1 draft is updated
        self.base_exercise.set_submission_draft(self.user.userprofile, [["key", "value3"]])
        self.assertEqual(len(self.base_exercise.submission_drafts.all()), 2) # No new draft should be created
        draft1 = self.base_exercise.get_submission_draft(self.user.userprofile)
        self.assertEqual(draft1.submission_data, [["key", "value3"]])
        draft2 = self.base_exercise.get_submission_draft(self.user2.userprofile)
        self.assertEqual(draft2.submission_data, [["key", "value2"]])

        # User 1 draft is deactvated
        self.base_exercise.unset_submission_draft(self.user.userprofile)
        self.assertEqual(len(self.base_exercise.submission_drafts.all()), 2) # The draft still exists but is inactive
        draft1 = self.base_exercise.get_submission_draft(self.user.userprofile)
        self.assertIsNone(draft1)
        draft2 = self.base_exercise.get_submission_draft(self.user2.userprofile)
        self.assertEqual(draft2.submission_data, [["key", "value2"]])

        # User 1 creates a new draft
        self.base_exercise.set_submission_draft(self.user.userprofile, [["key", "value4"]])
        self.assertEqual(len(self.base_exercise.submission_drafts.all()), 2) # The original draft should be reused
        draft1 = self.base_exercise.get_submission_draft(self.user.userprofile)
        self.assertEqual(draft1.submission_data, [["key", "value4"]])
        draft2 = self.base_exercise.get_submission_draft(self.user2.userprofile)
        self.assertEqual(draft2.submission_data, [["key", "value2"]])

    def test_enrollment_questionaire_opening_time(self):
        course_module = self.enrollment_exercise.course_module
        course_module.closing_time = self.two_days_from_now

        # Course and enrollment are open.
        self.course_instance.starting_time = self.yesterday
        self.course_instance.enrollment_starting_time = self.yesterday
        self.course_instance.save()
        course_module.opening_time = self.yesterday
        course_module.save()
        self.assertEqual(
            self.enrollment_exercise.check_submission_allowed(self.user.userprofile)[0],
            BaseExercise.SUBMIT_STATUS.ALLOWED,
        )

        # Only enrollment isn't open.
        self.course_instance.enrollment_starting_time = self.tomorrow
        self.course_instance.save()
        self.assertEqual(
            self.enrollment_exercise.check_submission_allowed(self.user.userprofile)[0],
            BaseExercise.SUBMIT_STATUS.CANNOT_ENROLL,
        )

        # Enrollment is open but the module is not.
        self.course_instance.enrollment_starting_time = self.yesterday
        self.course_instance.save()
        course_module.starting_time = self.tomorrow
        course_module.save()
        self.assertEqual(
            self.enrollment_exercise.check_submission_allowed(self.user.userprofile)[0],
            BaseExercise.SUBMIT_STATUS.ALLOWED,
        )

        # Course isn't open but enrollment is. Module is open.
        self.course_instance.enrollment_starting_time = self.yesterday
        self.course_instance.starting_time = self.tomorrow
        self.course_instance.save()
        course_module.starting_time = self.yesterday
        course_module.save()
        self.assertEqual(
            self.enrollment_exercise.check_submission_allowed(self.user.userprofile)[0],
            BaseExercise.SUBMIT_STATUS.ALLOWED,
        )

        # Course isn't open but enrollment is. Module is closed.
        self.course_instance.enrollment_starting_time = self.yesterday
        self.course_instance.starting_time = self.tomorrow
        self.course_instance.save()
        course_module.starting_time = self.tomorrow
        course_module.save()
        self.assertEqual(
            self.enrollment_exercise.check_submission_allowed(self.user.userprofile)[0],
            BaseExercise.SUBMIT_STATUS.ALLOWED,
        )

        # Course, enrollment and module are closed.
        self.course_instance.enrollment_starting_time = self.tomorrow
        self.course_instance.starting_time = self.tomorrow
        self.course_instance.save()
        course_module.starting_time = self.tomorrow
        course_module.save()
        self.assertEqual(
            self.enrollment_exercise.check_submission_allowed(self.user.userprofile)[0],
            BaseExercise.SUBMIT_STATUS.CANNOT_ENROLL,
        )

        # Course and enrollment are closed. Module is open.
        self.course_instance.enrollment_starting_time = self.tomorrow
        self.course_instance.starting_time = self.tomorrow
        self.course_instance.save()
        course_module.starting_time = self.yesterday
        course_module.save()
        self.assertEqual(
            self.enrollment_exercise.check_submission_allowed(self.user.userprofile)[0],
            BaseExercise.SUBMIT_STATUS.CANNOT_ENROLL,
        )

    def test_next_unassessed_submitter_view(self):
        # parses the user ID from the URL response of NextUnassessedSubmitterView for convenience. If the URL format is
        # different (e.g. redirect when all have been graded) return just the url
        def get_url_user_id(args=''):
            response = self.client.get(
                f"{exercise.get_absolute_url()}submitters/next-unassessed/{args}")
            try:
                return int(response.url.split('/submissions/')[1].split('/inspect/')[0])
            except Exception:
                return response.url

        def create_submission(user, submission_time):
            submission = Submission.objects.create(
                exercise=exercise,
            )
            submission.submitters.add(user)
            submission.submission_time = submission_time
            submission.save()
            return submission

        self.client.login(username="staff", password="staffPassword")

        exercise = BaseExercise.objects.create(
            order=10,
            name="Unassessed Exercise Submitter View",
            course_module=self.course_module,
            category=self.learning_object_category,
            url="unassessed",
            max_submissions=1,
        )
        exercise.save()

        user_submission = create_submission(self.user.userprofile, self.yesterday)

        user2_submission = create_submission(self.user2.userprofile, self.today)

        # user submission day before user2
        self.assertEqual(user_submission.id, get_url_user_id())

        user2_submission.submission_time = self.yesterday - timedelta(days=1)
        user2_submission.save()

        # now user2 submission is earlier
        self.assertEqual(user2_submission.id, get_url_user_id())

        # we should now expect to get user1's submission first since user2s earlier submission has been graded
        user2_submission.grader = self.teacher.userprofile
        user2_submission.save()
        self.assertEqual(user_submission.id, get_url_user_id())

        # test with prev parameter
        self.assertEqual(user_submission.id, get_url_user_id(f"?prev={self.user2.id}"))

        # remove grader for further tests
        user2_submission.grader = None
        user2_submission.save()

        self.assertEqual(
            exercise.get_url('submission-next-unassessed'),
            get_url_user_id(f"?prev={self.user2.userprofile.id}"),
        )
        self.assertEqual(user_submission.id, get_url_user_id())
        session = self.client.session
        del session['manual_assessment_skipped_submitters']
        session.save()

        # create a submission for user so the newest submission was made by user again and not user2
        user_earlier_submission = create_submission(self.user.userprofile, self.yesterday - timedelta(days=2))

        self.assertEqual(user_submission.id, get_url_user_id())

        user2_other_exercise_submission  = Submission.objects.create(
            exercise=self.exercise_with_attachment
        )
        user2_other_exercise_submission.submitters.add(self.user2.userprofile)
        user2_other_exercise_submission.submission_time = self.yesterday - timedelta(days=3)
        user2_other_exercise_submission.save()

        # an even earlier submission in another exercise doesn't matter
        self.assertEqual(user_submission.id, get_url_user_id())

        # we should now expect user2's submission to be shown because user1's latest submission has been graded
        user_earlier_submission.grader = self.teacher.userprofile
        user_earlier_submission.save()
        self.assertEqual(user2_submission.id, get_url_user_id())

        # grading in an older submission (not latest) should also mean user1 is skipped
        user_earlier_submission.grader = self.teacher.userprofile
        user_earlier_submission.save()
        user_submission.grader = None
        user_submission.save()
        self.assertEqual(user2_submission.id, get_url_user_id())

        # everything has been graded (we should get the submissions list)
        user2_submission.grader = self.teacher.userprofile
        user2_submission.save()
        self.assertEqual(exercise.get_submission_list_url(), get_url_user_id())

    def test_next_unassessed_submitter_skips_group_submission(self):
        exercise = BaseExercise.objects.create(
            order=10,
            name="Unassessed Group Exercise",
            course_module=self.course_module,
            category=self.learning_object_category,
            url="unassessed-groups",
        )
        group_submission = Submission.objects.create(exercise=exercise)
        group_submission.submitters.add(self.user.userprofile, self.user2.userprofile)
        group_submission.submission_time = self.yesterday
        group_submission.save()

        next_user = User.objects.create(username="next-user")
        next_partner = User.objects.create(username="next-partner")
        next_submission = Submission.objects.create(exercise=exercise)
        next_submission.submitters.add(next_user.userprofile, next_partner.userprofile)
        next_submission.submission_time = self.today
        next_submission.save()

        self.client.force_login(self.teacher)
        next_url = exercise.get_url('submission-next-unassessed')
        response = self.client.get(next_url, follow=True)
        self.assertEqual(response.request['PATH_INFO'], group_submission.get_inspect_url())

        class NextLinkParser(HTMLParser):
            href = None

            def handle_starttag(self, tag, attrs):
                href = dict(attrs).get('href', '')
                if tag == 'a' and href.startswith(f'{next_url}?prev='):
                    self.href = href

        def next_link(page):
            parser = NextLinkParser()
            parser.feed(page.content.decode())
            self.assertIsNotNone(parser.href)
            return parser.href

        response = self.client.get(next_link(response), follow=True)
        self.assertEqual(response.request['PATH_INFO'], next_submission.get_inspect_url())
        self.assertEqual(
            set(self.client.session['manual_assessment_skipped_submitters']),
            {self.user.userprofile.id, self.user2.userprofile.id},
        )
        self.assertTrue(self.client.session['manually_assessed_counter'].startswith('3 / 4 (75%)'))

        response = self.client.get(next_link(response), follow=True)
        self.assertEqual(response.request['PATH_INFO'], group_submission.get_inspect_url())
        self.assertEqual(self.client.session['manual_assessment_skipped_submitters'], [])

        assessment_data = {
            'points': 0,
            'mark_as_final': False,
            'assistant_feedback': '',
            'feedback': '',
        }
        response = self.client.post(group_submission.get_inspect_url(), assessment_data, follow=True)
        group_submission.refresh_from_db()
        self.assertEqual(group_submission.grader, self.teacher.userprofile)
        response = self.client.get(next_link(response), follow=True)
        self.assertEqual(response.request['PATH_INFO'], next_submission.get_inspect_url())
        self.assertEqual(self.client.session['manual_assessment_skipped_submitters'], [])

        response = self.client.post(next_submission.get_inspect_url(), assessment_data, follow=True)
        next_submission.refresh_from_db()
        self.assertEqual(next_submission.grader, self.teacher.userprofile)
        response = self.client.get(next_link(response), follow=True)
        self.assertEqual(response.request['PATH_INFO'], exercise.get_submission_list_url())

    def test_next_unassessed_submitter_skips_only_unassessed_group_members(self):
        exercise = BaseExercise.objects.create(
            name="Partially Assessed Group Exercise",
            course_module=self.course_module,
            category=self.learning_object_category,
            url="partially-assessed-groups",
        )
        assessed_submission = Submission.objects.create(exercise=exercise, grader=self.teacher.userprofile)
        assessed_submission.submitters.add(self.user.userprofile)
        assessed_submission.submission_time = self.yesterday - timedelta(days=1)
        assessed_submission.save()

        group_submission = Submission.objects.create(exercise=exercise)
        group_submission.submitters.add(self.user.userprofile, self.user2.userprofile)
        group_submission.submission_time = self.yesterday
        group_submission.save()

        next_user = User.objects.create(username="next-user")
        next_submission = Submission.objects.create(exercise=exercise)
        next_submission.submitters.add(next_user.userprofile)
        next_submission.submission_time = self.today
        next_submission.save()

        self.client.force_login(self.teacher)
        next_url = exercise.get_url('submission-next-unassessed')
        response = self.client.get(next_url, follow=True)
        self.assertEqual(response.request['PATH_INFO'], group_submission.get_inspect_url())
        self.assertEqual(group_submission.submitters.first(), self.user.userprofile)

        response = self.client.get(next_url, {
            'prev': self.user.userprofile.id,
            'prev_submission': group_submission.id,
        }, follow=True)
        self.assertEqual(response.request['PATH_INFO'], next_submission.get_inspect_url())
        self.assertEqual(self.client.session['manual_assessment_skipped_submitters'], [self.user2.userprofile.id])


class AggregatePointsTaggingsTest(ExerciseTestBase):
    """
    The student taggings are grouped per student once when the aggregated results
    table is built. These tests lock down the resulting Tags column, because the
    aggregation of taggings is done in Python instead of in a query.
    """

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.tag1 = UserTag(name="Tag one", course_instance=cls.course_instance, color="#000000")
        cls.tag2 = UserTag(name="Tag two", course_instance=cls.course_instance, color="#000000")
        UserTag.objects.bulk_create([cls.tag1, cls.tag2])
        cls.internal_user = User.objects.create(
            username="aggr_internal", first_name="In", last_name="Ternal")
        cls.internal_profile = cls.internal_user.userprofile
        cls.internal_profile.organization = settings.LOCAL_ORGANIZATION
        cls.internal_profile.save()
        cls.external_user = User.objects.create(
            username="aggr_external", first_name="Ex", last_name="Ternal")
        cls.external_profile = cls.external_user.userprofile
        cls.external_profile.organization = "mooc.fi"
        cls.external_profile.save()
        cls.no_tag_user = User.objects.create(
            username="aggr_notags", first_name="No", last_name="Tags")
        cls.no_tag_profile = cls.no_tag_user.userprofile
        cls.no_tag_profile.organization = settings.LOCAL_ORGANIZATION
        cls.no_tag_profile.save()
        UserTagging.objects.bulk_create([
            UserTagging(tag=cls.tag1, user=cls.internal_profile, course_instance=cls.course_instance),
            UserTagging(tag=cls.tag2, user=cls.internal_profile, course_instance=cls.course_instance),
            UserTagging(tag=cls.tag2, user=cls.external_profile, course_instance=cls.course_instance),
        ])
        cls.untagged_profiles = []
        for index in range(10):
            untagged_user = User.objects.create(
                username=f"aggr_untagged{index}", first_name="Unt", last_name=f"Agged{index}")
            untagged_profile = untagged_user.userprofile
            untagged_profile.organization = settings.LOCAL_ORGANIZATION
            untagged_profile.save()
            cls.untagged_profiles.append(untagged_profile)
        cls.tagged_profiles = [cls.internal_profile, cls.external_profile, cls.no_tag_profile]
        cls.profiles = cls.tagged_profiles + cls.untagged_profiles

    def _tags_of(self, sheet, profile):
        for row in sheet:
            if row['UserID'] == profile.user.id:
                return row['Tags'].split('|')
        self.fail(f"profile {profile.id} is missing from the aggregated results")

    def test_tags_are_attached_to_the_right_students(self):
        sheet, _ = aggregate_points(self.profiles, self.course_instance.taggings, [], [])
        internal, external, no_tags = (
            self._tags_of(sheet, p) for p in self.tagged_profiles)
        self.assertEqual(internal, [settings.INTERNAL_USER_LABEL.lower(), str(self.tag1.id), str(self.tag2.id)])
        self.assertEqual(external, [settings.EXTERNAL_USER_LABEL.lower(), str(self.tag2.id)])
        self.assertEqual(no_tags, [settings.INTERNAL_USER_LABEL.lower()])

    def test_taggings_of_other_course_instance_are_not_included(self):
        other_instance = CourseInstance.objects.create(
            instance_name="Aggr other",
            starting_time=self.today,
            ending_time=self.three_days_from_now,
            course=self.course,
            url="aggr-other",
        )
        other_tag = UserTag.objects.bulk_create([UserTag(
            name="Other instance tag", course_instance=other_instance, color="#000000")])[0]
        UserTagging.objects.create(
            tag=other_tag, user=self.internal_profile, course_instance=other_instance)
        sheet, _ = aggregate_points(self.tagged_profiles, self.course_instance.taggings, [], [])
        self.assertNotIn(str(other_tag.id), self._tags_of(sheet, self.internal_profile))

    def test_each_tagging_row_is_read_once(self):
        # Building the table must not walk through all taggings per student, so the
        # rows of students who have no tags at all are examined a linear number of
        # times. This is not about the number of queries: walking a prefetched list
        # per student is just as quadratic.
        profiles = self.profiles
        rows = []

        class CountedTagging(dict):
            def __getitem__(self, key):
                type(self).reads += 1
                return dict.__getitem__(self, key)

        CountedTagging.reads = 0
        # Many taggings belong to students who are not in the table at all
        for index in range(50):
            rows.append(CountedTagging({'user_id': 900000 + index, 'tag_id': self.tag1.id}))
        rows.append(CountedTagging({'user_id': self.internal_profile.id, 'tag_id': self.tag1.id}))
        rows.append(CountedTagging({'user_id': self.internal_profile.id, 'tag_id': self.tag2.id}))
        rows.append(CountedTagging({'user_id': self.external_profile.id, 'tag_id': self.tag2.id}))

        class PrefetchedTaggings:
            def __init__(self, values):
                self.values_rows = values
                self.fetches = 0

            def all(self):
                return self

            def values(self, *_fields):
                self.fetches += 1
                if self.fetches > 1:
                    raise AssertionError("taggings were fetched from the database more than once")
                return iter(self.values_rows)

        taggings = PrefetchedTaggings(rows)
        sheet, _ = aggregate_points(profiles, taggings, [], [])
        self.assertEqual(taggings.fetches, 1)
        self.assertLessEqual(
            CountedTagging.reads,
            3 * len(rows) + len(profiles),
            "every tagging row seems to be examined for each student",
        )
        self.assertEqual(
            self._tags_of(sheet, self.internal_profile),
            [settings.INTERNAL_USER_LABEL.lower(), str(self.tag1.id), str(self.tag2.id)])
        self.assertEqual(
            self._tags_of(sheet, self.external_profile),
            [settings.EXTERNAL_USER_LABEL.lower(), str(self.tag2.id)])
