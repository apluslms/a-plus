from datetime import timedelta
import json
from unittest.mock import patch
from urllib.parse import urlencode

import jwt
from django.conf import settings
from django.contrib.auth.models import Permission
from django.test import RequestFactory, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from aplus.api import api_reverse
from course.models import CourseInstance
from exercise.models import LTI1p3Exercise, Submission
from external_services.models import LTI1p3Service
from lib.api.constants import LTI_COMPLETION_SCORE
from lib.helpers import build_aplus_url
from lti_tool.utils import send_lti_points
from ..tests import CourseTestCase

class LTIScoresAPITest(CourseTestCase):
    SCORE_SCOPE = 'https://purl.imsglobal.org/spec/lti-ags/scope/score'
    LINE_ITEM_SCOPE = 'https://purl.imsglobal.org/spec/lti-ags/scope/lineitem.readonly'

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.service = LTI1p3Service.objects.create(
            menu_label="Test LTI tool",
            url="https://tool.example/exercise",
            login_url="https://tool.example/login",
            client_id="test-client",
            deployment_id="test-deployment",
            jwks_url="https://tool.example/jwks",
        )
        cls.exercise = LTI1p3Exercise.objects.create(
            name="LTI exercise",
            url="lti-exercise",
            course_module=cls.course_module,
            category=cls.learning_object_category,
            lti_service=cls.service,
            max_points=100,
            max_submissions=0,
        )

    def setUp(self):
        super().setUp()
        token = jwt.encode({
            'sub': self.service.client_id,
            'scope': f'{self.SCORE_SCOPE} {self.LINE_ITEM_SCOPE}',
            'exp': self.tomorrow,
        }, settings.APLUS_AUTH_LOCAL['PRIVATE_KEY'], algorithm='RS256')
        self.lti_client = APIClient()
        self.lti_client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        self.scores_url = api_reverse('course-lineitems-scores', kwargs={
            'course_id': self.current_course_instance.pk, 'id': self.exercise.pk,
        })

    def post_score(self, **overrides):
        data = {
            'timestamp': self.today.isoformat(),
            'scoreGiven': 55,
            'scoreMaximum': 100,
            'activityProgress': 'Completed',
            'gradingProgress': 'FullyGraded',
            'userId': str(self.user.pk),
        }
        data.update(overrides)
        return self.lti_client.post(self.scores_url, data, format='json')

    def test_access_token_identifies_registered_tool(self):
        url = reverse('external-services-token')
        assertion = jwt.encode({
            'iss': self.service.client_id,
            'sub': self.service.client_id,
            'aud': build_aplus_url(url),
            'exp': self.tomorrow,
        }, settings.APLUS_AUTH_LOCAL['PRIVATE_KEY'], algorithm='RS256')
        with patch('external_services.lti1p3.jwt.PyJWKClient') as jwks:
            jwks.return_value.get_signing_key_from_jwt.return_value.key = settings.APLUS_AUTH_LOCAL['PUBLIC_KEY']
            form = {
                'grant_type': 'client_credentials',
                'client_assertion_type': 'urn:ietf:params:oauth:client-assertion-type:jwt-bearer',
                'client_assertion': assertion,
                'scope': self.SCORE_SCOPE,
            }
            response = self.client.post(url, urlencode(form), content_type='application/x-www-form-urlencoded')
        self.assertEqual(response.status_code, 200, response.content)
        self.lti_client.credentials(HTTP_AUTHORIZATION=f'Bearer {response.json()["access_token"]}')
        self.assertEqual(self.post_score().status_code, 200)

    def test_line_items_are_scoped_to_course_and_tool(self):
        other_tool = LTI1p3Service.objects.create(client_id='another-tool')
        other_exercise = LTI1p3Exercise.objects.create(
            name='Other LTI exercise', url='other-lti-exercise', course_module=self.course_module,
            category=self.learning_object_category, lti_service=other_tool,
        )
        course_id = self.current_course_instance.pk
        response = self.lti_client.get(api_reverse('course-lineitems-list', kwargs={'course_id': course_id}))
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item['label'] for item in response.json()], [str(self.exercise)])
        for kwargs in (
            {'course_id': course_id, 'id': other_exercise.pk},
            {'course_id': self.future_course_instance.pk, 'id': self.exercise.pk},
        ):
            with self.subTest(kwargs=kwargs):
                url = api_reverse('course-lineitems-scores', kwargs=kwargs)
                self.assertEqual(self.lti_client.post(url, {}, format='json').status_code, 404)

    def test_scores_compare_bonus_adjusted_grade_and_preserve_invalidated_submission(self) -> None:
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.2
        self.course_module.early_submission_deadline = self.tomorrow
        self.course_module.save()

        submission = Submission.objects.create(
            exercise=self.exercise,
            status=Submission.STATUS.READY,
            feedback="original feedback",
        )
        submission.submitters.add(self.user.userprofile)
        submission.set_points(50, 100)
        self.assertEqual(submission.grade, 60)
        submission.set_invalidated()
        submission.save()

        response = self.post_score()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Submission.objects.filter(exercise=self.exercise).count(), 1)
        submission.refresh_from_db()
        self.assertEqual(submission.status, Submission.STATUS.INVALIDATED)
        self.assertEqual(submission.grade, 60)
        self.assertEqual(submission.feedback, "original feedback")

        submission.set_revalidated()
        submission.save()
        response = self.post_score()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Submission.objects.filter(exercise=self.exercise).count(), 1)
        submission.refresh_from_db()
        self.assertEqual(submission.status, Submission.STATUS.READY)
        self.assertEqual(submission.grade, 66)

        response = self.post_score(userId=str(self.user1.pk), scoreGiven=0)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Submission.objects.filter(exercise=self.exercise).count(), 2)
        zero_score_submission = Submission.objects.get(
            exercise=self.exercise,
            submitters=self.user1.userprofile,
        )
        self.assertEqual(zero_score_submission.grade, 0)

    def test_scores_keep_the_first_submitted_time_for_later_grades(self) -> None:
        deadline = self.today + (self.tomorrow - self.today) / 2
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.2
        self.course_module.early_submission_deadline = deadline
        self.course_module.save()

        response = self.post_score(activityProgress='Submitted', gradingProgress='PendingManual', scoreGiven=None)
        self.assertEqual(response.status_code, 200)
        submission = Submission.objects.get(exercise=self.exercise)
        self.assertFalse(submission.is_graded)
        self.assertEqual(submission.submission_time, self.today)

        # A repeat of the same submitted status must not move the inferred submittedAt.
        progress_time = deadline + timedelta(minutes=1)
        self.assertEqual(self.post_score(
            timestamp=progress_time.isoformat(),
            activityProgress='Submitted',
            gradingProgress='PendingManual',
            scoreGiven=None,
            submission={'submittedAt': None},
        ).status_code, 200)

        final_time = self.tomorrow + timedelta(minutes=1)
        self.assertEqual(self.post_score(timestamp=final_time.isoformat(), submission=None).status_code, 200)
        submission.refresh_from_db()
        self.assertEqual(submission.status, Submission.STATUS.READY)
        self.assertEqual(submission.grade, 66)
        self.assertEqual(submission.early_submission_bonus_applied, 0.2)
        self.assertEqual(submission.submission_time, self.today)
        self.assertEqual(submission.grading_time, final_time)

    def test_scores_use_explicit_attempt_time(self) -> None:
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.2
        self.course_module.early_submission_deadline = self.today + timedelta(hours=1)
        self.course_module.save()

        started_at = self.today - timedelta(hours=1)
        self.assertEqual(self.post_score(
            timestamp=started_at.isoformat(), scoreGiven=0,
            activityProgress='InProgress', gradingProgress='Pending',
        ).status_code, 200)
        final_time = self.tomorrow + timedelta(minutes=1)
        self.assertEqual(self.post_score(
            timestamp=final_time.isoformat(), submission={'submittedAt': self.today.isoformat()},
        ).status_code, 200)

        submission = Submission.objects.get(exercise=self.exercise)
        self.assertEqual(submission.grade, 66)
        self.assertEqual(submission.submission_time, self.today)
        self.assertEqual(submission.grading_time, final_time)

    def test_scores_apply_the_bonus_tier_at_the_reported_submission_time(self) -> None:
        cutoff = self.today + timedelta(hours=4)
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.4
        self.course_module.early_submission_deadline = cutoff
        self.course_module.closing_time = cutoff + timedelta(hours=8)
        self.course_module.early_bonus_decay_steps = 4
        self.course_module.save()

        # The second step starts exactly two hours after the cutoff (20% bonus).
        submitted_at = cutoff + timedelta(hours=2)
        graded_at = cutoff + timedelta(hours=9)
        response = self.post_score(
            timestamp=graded_at.isoformat(),
            scoreGiven=80,
            submission={'submittedAt': submitted_at.isoformat()},
            **{LTI_COMPLETION_SCORE: 70},
        )

        self.assertEqual(response.status_code, 200, response.content)
        submission = Submission.objects.get(exercise=self.exercise)
        self.assertEqual(submission.status, Submission.STATUS.READY)
        self.assertEqual(submission.submission_time, submitted_at)
        self.assertEqual(submission.grading_time, graded_at)
        self.assertEqual(submission.early_submission_bonus_applied, 0.2)
        self.assertEqual((submission.grade, submission.completion_points), (96, 70))

    def test_equal_final_grade_replaces_provisional_points(self) -> None:
        response = self.post_score(scoreGiven=50, gradingProgress='PendingManual')
        self.assertEqual(response.status_code, 200)
        submission = Submission.objects.get(exercise=self.exercise)
        self.assertFalse(submission.is_graded)

        final_time = self.today + timedelta(minutes=1)
        response = self.post_score(timestamp=final_time.isoformat(), scoreGiven=25.2, scoreMaximum=50)
        self.assertEqual(response.status_code, 200)
        submission.refresh_from_db()
        self.assertEqual(submission.status, Submission.STATUS.READY)
        self.assertEqual(submission.grade, 50)
        self.assertEqual(submission.base_grade, 50.4)
        self.assertEqual(submission.service_points, 25)
        self.assertEqual(submission.service_max_points, 50)
        self.assertEqual(submission.submission_time, self.today)
        self.assertEqual(submission.grading_time, final_time)

    def test_unofficial_score_does_not_replace_official_grade(self):
        self.learning_object_category.accept_unofficial_submits = True
        self.learning_object_category.save(update_fields=['accept_unofficial_submits'])
        self.assertEqual(self.post_score(scoreGiven=50).status_code, 200)
        late_time = self.tomorrow + timedelta(minutes=1)
        self.assertEqual(self.post_score(
            timestamp=late_time.isoformat(), scoreGiven=80, submission={'submittedAt': late_time.isoformat()},
        ).status_code, 200)

        submission = Submission.objects.get(exercise=self.exercise)
        self.assertEqual(submission.status, Submission.STATUS.READY)
        self.assertEqual(submission.grade, 50)
        self.assertEqual(submission.completion_points, 50)
        self.assertEqual(submission.submission_time, self.today)
        self.assertEqual(submission.grading_time, self.today)

        # A regrade of the original attempt identifies it with the original submittedAt.
        regrade_time = late_time + timedelta(minutes=1)
        self.assertEqual(self.post_score(
            timestamp=regrade_time.isoformat(), scoreGiven=70, submission={'submittedAt': self.today.isoformat()},
        ).status_code, 200)
        submission.refresh_from_db()
        self.assertEqual(submission.status, Submission.STATUS.READY)
        self.assertEqual(submission.grade, 70)
        self.assertEqual(submission.submission_time, self.today)
        self.assertEqual(submission.grading_time, regrade_time)

    def test_two_step_unofficial_attempt_does_not_poison_official_submitted_at(self) -> None:
        self.learning_object_category.accept_unofficial_submits = True
        self.learning_object_category.save(update_fields=['accept_unofficial_submits'])
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.2
        self.course_module.early_submission_deadline = self.today + timedelta(hours=6)
        self.course_module.save()

        self.assertEqual(self.post_score(scoreGiven=50).status_code, 200)
        late_time = self.tomorrow + timedelta(minutes=1)
        # Step 1: score-less PendingManual unofficial attempt after deadline.
        self.assertEqual(self.post_score(
            timestamp=late_time.isoformat(),
            scoreGiven=None,
            activityProgress='Submitted',
            gradingProgress='PendingManual',
            submission={'submittedAt': late_time.isoformat()},
        ).status_code, 200)
        # Step 2: FullyGraded unofficial score without submittedAt is rejected.
        self.assertEqual(self.post_score(
            timestamp=(late_time + timedelta(minutes=1)).isoformat(),
            scoreGiven=80,
        ).status_code, 200)
        # Step 3: Further updates still refer to the active unofficial attempt.
        self.assertEqual(self.post_score(
            timestamp=(late_time + timedelta(minutes=2)).isoformat(), scoreGiven=100,
        ).status_code, 200)
        self.assertEqual(Submission.objects.get(exercise=self.exercise).grade, 60)

        # An explicit regrade of the original attempt can still update the grade.
        regrade_time = late_time + timedelta(minutes=3)
        self.assertEqual(self.post_score(
            timestamp=regrade_time.isoformat(),
            scoreGiven=70,
            submission={'submittedAt': self.today.isoformat()},
        ).status_code, 200)

        submission = Submission.objects.get(exercise=self.exercise)
        self.assertEqual(submission.status, Submission.STATUS.READY)
        self.assertEqual(submission.grade, 84)
        self.assertEqual(submission.submission_time, self.today)
        self.assertEqual(submission.grading_time, regrade_time)

    def test_provisional_submitted_score_with_points_records_pending_timestamp(self) -> None:
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.2
        self.course_module.early_submission_deadline = self.today + timedelta(hours=6)
        self.course_module.save()

        # First official early submission receives the 20% bonus.
        self.assertEqual(self.post_score(scoreGiven=50).status_code, 200)
        submission = Submission.objects.get(exercise=self.exercise)
        self.assertEqual(submission.grade, 60)

        # Second attempt submitted AFTER the early deadline sends a provisional
        # score with non-null scoreGiven and activityProgress='Submitted'.
        after_early = self.today + timedelta(hours=7)
        self.assertEqual(self.post_score(
            timestamp=after_early.isoformat(),
            scoreGiven=70,
            activityProgress='Submitted',
            gradingProgress='PendingManual',
        ).status_code, 200)

        # Final FullyGraded score omits submittedAt; it must use the second
        # attempt's pending timestamp rather than reusing the early timestamp.
        final_time = after_early + timedelta(minutes=5)
        self.assertEqual(self.post_score(
            timestamp=final_time.isoformat(),
            scoreGiven=80,
        ).status_code, 200)

        submission.refresh_from_db()
        self.assertEqual(submission.status, Submission.STATUS.READY)
        self.assertEqual(submission.grade, 80)
        self.assertEqual(submission.submission_time, after_early)
        self.assertEqual(submission.grading_time, final_time)

    def test_restart_clears_the_active_attempt_without_moving_winning_grade(self):
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.2
        self.course_module.early_submission_deadline = self.today + timedelta(hours=6)
        self.course_module.save()
        self.assertEqual(self.post_score(scoreGiven=50).status_code, 200)

        started = self.today + timedelta(hours=7)
        self.assertEqual(self.post_score(
            timestamp=started.isoformat(), scoreGiven=None,
            activityProgress='Started', gradingProgress='NotReady',
        ).status_code, 200)
        submission = Submission.objects.get(exercise=self.exercise)
        self.assertEqual((submission.grade, submission.submission_time), (60, self.today))

        completed = started + timedelta(minutes=1)
        self.assertEqual(self.post_score(timestamp=completed.isoformat(), scoreGiven=80).status_code, 200)
        submission.refresh_from_db()
        self.assertEqual((submission.grade, submission.submission_time), (80, completed))
        self.assertIsNone(submission.early_submission_bonus_applied)

    def test_repeated_progress_keeps_pending_attempt_time_after_an_official_grade(self):
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.2
        self.course_module.early_submission_deadline = self.today + timedelta(hours=6)
        self.course_module.save()
        self.assertEqual(self.post_score(scoreGiven=30).status_code, 200)

        submitted_at = self.today + timedelta(hours=2)
        self.assertEqual(self.post_score(
            timestamp=submitted_at.isoformat(), scoreGiven=None,
            activityProgress='Submitted', gradingProgress='PendingManual',
        ).status_code, 200)
        self.assertEqual(self.post_score(
            timestamp=(submitted_at + timedelta(hours=5)).isoformat(), scoreGiven=80,
            activityProgress='Submitted', gradingProgress='PendingManual',
        ).status_code, 200)
        self.assertEqual(self.post_score(
            timestamp=(submitted_at + timedelta(hours=6)).isoformat(), scoreGiven=80,
        ).status_code, 200)
        submission = Submission.objects.get(exercise=self.exercise)
        self.assertEqual((submission.grade, submission.submission_time), (96, submitted_at))

    def test_reset_clears_tool_scores_and_blocks_older_updates_even_without_a_submission(self):
        self.assertEqual(self.post_score().status_code, 200)
        reset_time = self.today + timedelta(minutes=2)
        for user in (self.user, self.user1):
            with self.subTest(user=user):
                self.assertEqual(self.post_score(
                    userId=str(user.pk), timestamp=reset_time.isoformat(), scoreGiven=None,
                    activityProgress='Initialized', gradingProgress='NotReady',
                ).status_code, 200)
                self.assertEqual(self.post_score(
                    userId=str(user.pk), timestamp=(reset_time - timedelta(minutes=1)).isoformat(), scoreGiven=90,
                ).status_code, 200)

        submission = Submission.objects.get(exercise=self.exercise)
        self.assertEqual(submission.submitters.get(), self.user.userprofile)
        self.assertFalse(submission.is_graded)
        self.assertEqual((submission.grade, submission.completion_points), (0, 0))
        self.assertIsNone(submission.grading_time)
        self.assertEqual(self.post_score(
            timestamp=(reset_time + timedelta(minutes=1)).isoformat(), scoreGiven=40,
        ).status_code, 200)
        submission.refresh_from_db()
        self.assertEqual(submission.grade, 40)

    def test_reset_preserves_a_staff_grade(self):
        self.assertEqual(self.post_score().status_code, 200)
        submission = Submission.objects.get(exercise=self.exercise)
        submission.grader = self.grader.userprofile
        submission.set_points(45, 100, no_penalties=True)
        submission.save()

        self.assertEqual(self.post_score(
            timestamp=(self.today + timedelta(minutes=1)).isoformat(), scoreGiven=None,
            activityProgress='Initialized', gradingProgress='NotReady',
        ).status_code, 200)
        submission.refresh_from_db()
        self.assertTrue(submission.is_graded)
        self.assertEqual(submission.grade, 45)

    def test_first_update_recovers_legacy_event_order_and_pending_time(self):
        pending_time = self.today + timedelta(hours=1)
        submission = Submission.objects.create(
            exercise=self.exercise,
            status=Submission.STATUS.READY,
            grade=50,
            grading_data={'lti_ags': {
                'timestamp': pending_time.isoformat(),
                'submitted_at': self.today.isoformat(),
                'pending_submitted_at': pending_time.isoformat(),
            }},
        )
        submission.submitters.add(self.user.userprofile)
        self.assertEqual(self.post_score(scoreGiven=100).status_code, 200)
        submission.refresh_from_db()
        self.assertEqual(submission.grade, 50)

        self.assertEqual(self.post_score(
            timestamp=(pending_time + timedelta(minutes=1)).isoformat(), scoreGiven=80,
        ).status_code, 200)
        submission.refresh_from_db()
        self.assertEqual((submission.grade, submission.submission_time), (80, pending_time))

    def test_scores_reject_invalid_numeric_bounds(self) -> None:
        for overrides in (
            {'scoreGiven': -1, 'scoreMaximum': 100},
            {'scoreGiven': 50, 'scoreMaximum': -10},
            {'scoreGiven': 50, 'scoreMaximum': 0},
            {'scoreGiven': 0, 'scoreMaximum': 0},
            {'scoreGiven': 50, 'scoreMaximum': None},
        ):
            with self.subTest(overrides=overrides):
                self.assertEqual(self.post_score(**overrides).status_code, 400)
        for raw_score in ('NaN', 'Infinity'):
            with self.subTest(raw_score=raw_score):
                raw_body = (
                    f'{{"timestamp": "{self.today.isoformat()}", "scoreGiven": {raw_score}, '
                    f'"scoreMaximum": 100, "activityProgress": "Completed", '
                    f'"gradingProgress": "FullyGraded", "userId": "{self.user.pk}"}}'
                )
                response = self.lti_client.post(self.scores_url, raw_body, content_type='application/json')
                self.assertEqual(response.status_code, 400)
        self.assertEqual(Submission.objects.filter(exercise=self.exercise).count(), 0)

    def test_completion_score_is_validated_scaled_and_penalized_separately(self):
        for completion in (-1, 103, 'NaN', 'Infinity'):
            with self.subTest(completion=completion):
                response = self.post_score(scoreGiven=102, **{LTI_COMPLETION_SCORE: completion})
                self.assertEqual(response.status_code, 400)
        self.assertFalse(Submission.objects.filter(exercise=self.exercise).exists())
        self.course_module.late_submissions_allowed = True
        self.course_module.late_submission_deadline = self.two_days_from_now
        self.course_module.late_submission_penalty = 0.5
        self.course_module.save()
        self.assertEqual(self.post_score(
            timestamp=(self.tomorrow + timedelta(minutes=1)).isoformat(), scoreGiven=204, scoreMaximum=200,
            **{LTI_COMPLETION_SCORE: 170},
        ).status_code, 200)
        submission = Submission.objects.get(exercise=self.exercise)
        self.assertEqual((submission.grade, submission.completion_points), (51, 42))
        submission.approve_penalized_submission()
        self.assertEqual((submission.grade, submission.completion_points), (102, 85))

    def test_aplus_regrade_sends_a_new_timestamp_and_bonus_free_completion(self):
        source_module = self.course_module_with_reading_open
        source_module.early_submission_bonus_in_use = True
        source_module.early_submission_bonus = 0.2
        source_module.early_submission_deadline = self.today + timedelta(hours=1)
        source_module.save()
        self.base_exercise.course_module = source_module
        self.base_exercise.max_points = 100
        self.base_exercise.save()
        self.submission.exercise = self.base_exercise
        self.submission.submission_time = self.today
        self.submission.meta_data = {'lti-launch-id': 'test-launch'}
        request = RequestFactory().get('/')

        with patch('lti_tool.utils.DjangoMessageLaunch.from_cache') as load:
            launch = load.return_value
            launch.get_launch_data.return_value = {'email': self.user.username, 'sub': str(self.user.pk)}
            for revision, score, award in ((1, 50, 60), (2, 85, 102)):
                self.submission.set_points(score, 100)
                self.submission.set_ready()
                self.submission.save()
                graded_at = self.today + timedelta(minutes=revision)
                with patch('lti_tool.utils.timezone.now', return_value=graded_at):
                    send_lti_points(request, self.submission)

                grade = launch.get_ags.return_value.put_grade.call_args.args[0]
                payload = json.loads(grade.get_value())
                self.assertEqual(payload['timestamp'], graded_at.isoformat(timespec='microseconds'))
                self.assertEqual(payload['submission']['submittedAt'], self.today.isoformat(timespec='microseconds'))
                self.assertEqual(payload['scoreGiven'], award)
                self.assertEqual(payload[LTI_COMPLETION_SCORE], score)
                self.assertEqual(self.post_score(**payload).status_code, 200)

        received = Submission.objects.get(exercise=self.exercise)
        self.assertEqual((received.grade, received.completion_points), (102, 85))

    def test_lower_final_score_replaces_provisional_points(self) -> None:
        self.assertEqual(self.post_score(scoreGiven=80, gradingProgress='PendingManual').status_code, 200)
        final_time = self.today + timedelta(minutes=1)
        self.assertEqual(self.post_score(timestamp=final_time.isoformat(), scoreGiven=40).status_code, 200)
        self.assertEqual(self.post_score(
            timestamp=(final_time + timedelta(minutes=1)).isoformat(), scoreGiven=90, gradingProgress='PendingManual',
        ).status_code, 200)

        submission = Submission.objects.get(exercise=self.exercise)
        self.assertEqual(submission.status, Submission.STATUS.READY)
        self.assertEqual(submission.grade, 40)
        self.assertEqual(submission.completion_points, 40)
        self.assertEqual(submission.grading_time, final_time)

    def test_lower_final_grade_can_improve_completion(self) -> None:
        deadline = self.today + (self.tomorrow - self.today) / 2
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.2
        self.course_module.early_submission_deadline = deadline
        self.course_module.save()

        self.assertEqual(self.post_score(scoreGiven=85).status_code, 200)
        self.assertEqual(self.post_score(
            timestamp=deadline.isoformat(), scoreGiven=100, submission={'submittedAt': deadline.isoformat()},
        ).status_code, 200)

        submission = Submission.objects.get(exercise=self.exercise)
        self.assertEqual(submission.status, Submission.STATUS.READY)
        self.assertEqual(submission.grade, 102)
        self.assertEqual(submission.base_grade, 85)
        self.assertEqual(submission.service_points, 85)
        self.assertEqual(submission.completion_points, 100)
        self.assertEqual(submission.manual_assessment_points, 85)
        self.assertEqual(submission.submission_time, self.today)
        self.assertEqual(submission.grading_time, self.today)

        stale_time = self.today + timedelta(minutes=1)
        self.assertEqual(self.post_score(timestamp=stale_time.isoformat(), scoreGiven=110).status_code, 200)
        submission.refresh_from_db()
        self.assertEqual(submission.grade, 102)
        self.assertEqual(submission.completion_points, 100)

        self.assertEqual(self.post_score(
            timestamp=(deadline + timedelta(minutes=1)).isoformat(), scoreGiven=86,
            submission={'submittedAt': self.today.isoformat()},
        ).status_code, 200)
        submission.refresh_from_db()
        self.assertEqual(submission.grade, 103)
        self.assertEqual(submission.completion_points, 100)

    def test_completion_update_respects_invalidation_guard(self) -> None:
        self.course_module.early_submission_bonus_in_use = True
        self.course_module.early_submission_bonus = 0.2
        deadline = self.today + (self.tomorrow - self.today) / 2
        self.course_module.early_submission_deadline = deadline
        self.course_module.save()
        self.assertEqual(self.post_score(scoreGiven=85).status_code, 200)

        original_save = Submission.save

        def save_after_invalidation(submission, *args, **kwargs):
            Submission.objects.filter(pk=submission.pk).update(status=Submission.STATUS.INVALIDATED)
            original_save(submission, *args, **kwargs)

        with patch.object(Submission, 'save', autospec=True, side_effect=save_after_invalidation):
            self.assertEqual(self.post_score(
                timestamp=deadline.isoformat(), scoreGiven=100, submission={'submittedAt': deadline.isoformat()},
            ).status_code, 200)

        submission = Submission.objects.get(exercise=self.exercise)
        self.assertEqual(submission.status, Submission.STATUS.INVALIDATED)
        self.assertEqual(submission.grade, 102)
        self.assertEqual(submission.completion_points, 85)

    def test_scores_allow_extra_credit(self):
        self.assertEqual(self.post_score(scoreGiven=120).status_code, 200)
        submission = Submission.objects.get(exercise=self.exercise)
        self.assertEqual(submission.grade, 120)
        self.assertEqual(submission.service_points, 120)
        self.assertEqual(submission.service_max_points, 100)

    def test_approving_late_score_keeps_extra_credit(self):
        self.course_module.late_submissions_allowed = True
        self.course_module.late_submission_deadline = self.tomorrow + timedelta(days=1)
        self.course_module.late_submission_penalty = 0.1
        self.course_module.save()

        timestamp = self.tomorrow + timedelta(minutes=1)
        self.assertEqual(self.post_score(timestamp=timestamp.isoformat(), scoreGiven=120).status_code, 200)
        submission = Submission.objects.get(exercise=self.exercise)
        self.assertEqual(submission.grade, 108)

        submission.approve_penalized_submission()
        submission.save()
        submission.refresh_from_db()
        self.assertEqual(submission.grade, 120)
        self.assertIsNone(submission.late_penalty_applied)

    def test_approving_late_fractional_scores_preserves_precision_and_extra_credit(self) -> None:
        self.course_module.late_submissions_allowed = True
        self.course_module.late_submission_deadline = self.tomorrow + timedelta(days=1)
        self.course_module.late_submission_penalty = 0.5
        self.course_module.save()

        timestamp = self.tomorrow + timedelta(minutes=1)
        for user, score_given, late_grade, approved_grade in (
            (self.user, 0.8, 40, 80),
            (self.user1, 1.2, 60, 120),
        ):
            with self.subTest(score_given=score_given):
                response = self.post_score(
                    userId=str(user.pk),
                    timestamp=timestamp.isoformat(),
                    scoreGiven=score_given,
                    scoreMaximum=1.0,
                )
                self.assertEqual(response.status_code, 200)
                submission = Submission.objects.get(exercise=self.exercise, submitters=user.userprofile)
                self.assertEqual(submission.grade, late_grade)

                submission.approve_penalized_submission()
                submission.save()
                submission.refresh_from_db()
                self.assertEqual(submission.grade, approved_grade)
                self.assertEqual(submission.completion_points, approved_grade)
                self.assertIsNone(submission.late_penalty_applied)

class CourseInstanceAPITest(CourseTestCase):
    # uses the same setUpTestData as for normal tests

    @override_settings(BASE_URL="http://testserver/")
    def test_get_courselist(self):
        """
        Test if list of courses are given correctly via REST.
        This does not need any authentication.
        """
        client = APIClient()
        client.force_authenticate(user=self.superuser)
        response = client.get('/api/v2/courses/')

        model = {
            'count': 4,
            'next': None,
            'previous': None,
        }

        for key in model: # pylint: disable=consider-using-dict-items
            with self.subTest(key=key):
                self.assertIn(key, response.data)
                self.assertEqual(response.data[key], model[key])

        results = [
            {
                'id': 1,
                'url': 'http://testserver/api/v2/courses/1',
                'html_url': 'http://testserver/Course-Url/T-00.1000_d0/',
                'code': '123456',
                'name': 'test course',
                'instance_name': 'Fall 2011 day 0'
            },
            {
                'id': 2,
                'url': 'http://testserver/api/v2/courses/2',
                'html_url': 'http://testserver/Course-Url/T-00.1000_d1/',
                'code': '123456',
                'name': 'test course',
                'instance_name': 'Fall 2011 day 1'
            },
            {
                'id': 3,
                'url': 'http://testserver/api/v2/courses/3',
                'html_url': 'http://testserver/Course-Url/T-00.1000_d2/',
                'code': '123456',
                'name': 'test course',
                'instance_name': 'Fall 2011 day 2'
            },
            {
                'id': 4,
                'url': 'http://testserver/api/v2/courses/4',
                'html_url': 'http://testserver/Course-Url/T-00.1000_hidden/',
                'code': '123456',
                'name': 'test course',
                'instance_name': 'Secret super course'
            },
        ]

        self.assertIn('results', response.data)
        r = response.data['results']
        self.assertEqual(len(r), len(results), "Wrong number of results")
        for course in results:
            with self.subTest(id=course['id'], course=course):
                u = next((u for u in r if u.get('id') == course['id']), None)
                self.assertNotEqual(u, None, "Course with id %s not found from the result list" % (course['id'],))
                u = dict(u) # convert OrderedDict to dict for more clear error messages
                self.assertDictEqual(u, course)

        # check that there is no extra fields
        model['results'] = results
        self.assertCountEqual(response.data, model)

    def test_post_course(self):
        client = APIClient()
        client.force_authenticate(user=self.superuser)
        response = client.post(
            "/api/v2/courses/",
            {
                "code": "CS-TEST",
                "name": "TestiCourse",
                "course_url": "cstest",
                "instance_name": "Fall 2021",
                "url": "fall2021",
                "language": "en",
                "starting_time": "2022-01-01T12:00",
                "ending_time": "2022-05-31T12:00",
                "visible_to_students": False,
                "configure_url": "https://grader.cs.aalto.fi/test/url/",
                "teachers": [
                    "staff",
                    "newteacher"
                ]
            },
            format='json'
        )
        data = response.data
        self.assertEqual(data['id'], 5)

        course = CourseInstance.objects.get(id=5)
        self.assertEqual(course.instance_name, "Fall 2021")
        self.assertEqual(course.url, "fall2021")

        t = map(lambda x: x.user.username, course.teachers)
        self.assertIn('staff', t)
        self.assertIn('newteacher', t)

    def test_put_course(self):
        client = APIClient()
        client.force_authenticate(user=self.superuser)
        response = client.put(
            "/api/v2/courses/2/",
            {
                "code": "123456",
                "name": "test course",
                "course_url": "Course-Url",
                "instance_name": "Fall 2011 day 1 fixed",
                "url": "T-00.1000_d0-fixed",
                "language": "en",
                "starting_time": "2022-01-01T12:00",
                "ending_time": "2022-05-31T12:00",
                "visible_to_students": False,
                "configure_url": "https://grader.cs.aalto.fi/test/url/",
                "teachers": [
                    "staff",
                    "newteacher"
                ]
            },
            format='json'
        )
        data = response.data
        self.assertEqual(data['id'], 2)

        course = CourseInstance.objects.get(id=2)
        self.assertEqual(course.instance_name, "Fall 2011 day 1 fixed")
        self.assertEqual(course.url, "T-00.1000_d0-fixed")

        t = map(lambda x: x.user.username, course.teachers)
        self.assertIn('staff', t)
        self.assertIn('newteacher', t)

    def test_get_current_teachers(self):
        self.user.email = 'teacher1@example.com'
        self.user.save(update_fields=['email'])
        self.user1.email = 'teacher2@example.com'
        self.user1.save(update_fields=['email'])
        self.user2.email = 'pastteacher@example.com'
        self.user2.save(update_fields=['email'])

        self.current_course_instance.add_teacher(self.user.userprofile)
        self.current_course_instance.add_teacher(self.user1.userprofile)
        self.future_course_instance.add_teacher(self.user1.userprofile)
        self.past_course_instance.add_teacher(self.user2.userprofile)

        client = APIClient()
        client.force_authenticate(user=self.superuser)
        response = client.get('/api/v2/courses/current-teachers/')

        self.assertEqual(response.status_code, 200)
        self.assertIn('count', response.data)
        self.assertIn('results', response.data)

        results = response.data['results']
        self.assertEqual(response.data['count'], 2)
        self.assertEqual(len(results), 2)

        emails = sorted(row['email'] for row in results)
        self.assertEqual(emails, ['teacher1@example.com', 'teacher2@example.com'])

    def test_get_current_teachers_requires_permission(self):
        self.current_course_instance.add_teacher(self.user.userprofile)

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.get('/api/v2/courses/current-teachers/')
        self.assertEqual(response.status_code, 403)

    def test_get_current_teachers_with_permission(self):
        self.current_course_instance.add_teacher(self.user1.userprofile)
        self.user1.email = 'teacher2@example.com'
        self.user1.save(update_fields=['email'])

        permission = Permission.objects.get(
            content_type__app_label='course',
            codename='view_current_teachers',
        )
        self.user.user_permissions.add(permission)

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.get('/api/v2/courses/current-teachers/')

        self.assertEqual(response.status_code, 200)
        emails = [row['email'] for row in response.data['results']]
        self.assertIn('teacher2@example.com', emails)

    def test_get_current_teachers_ended_within_days(self):
        self.user.email = 'teacher1@example.com'
        self.user.save(update_fields=['email'])
        self.user2.email = 'pastteacher@example.com'
        self.user2.save(update_fields=['email'])

        self.current_course_instance.add_teacher(self.user.userprofile)
        self.past_course_instance.add_teacher(self.user2.userprofile)

        client = APIClient()
        client.force_authenticate(user=self.superuser)
        response = client.get('/api/v2/courses/current-teachers/?ended_within_days=365')

        self.assertEqual(response.status_code, 200)
        emails = sorted(row['email'] for row in response.data['results'])
        self.assertEqual(emails, ['pastteacher@example.com', 'teacher1@example.com'])

    def test_get_current_teachers_ended_within_days_invalid(self):
        client = APIClient()
        client.force_authenticate(user=self.superuser)

        response = client.get('/api/v2/courses/current-teachers/?ended_within_days=abc')
        self.assertEqual(response.status_code, 400)

        response = client.get('/api/v2/courses/current-teachers/?ended_within_days=-1')
        self.assertEqual(response.status_code, 400)
