from datetime import timedelta

from django.conf import settings
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.contrib.auth.models import User
from django.utils import timezone

from rest_framework.test import APIClient
from django.db.models import Count

from course.models import Course, CourseInstance, CourseModule
from exercise.models import BaseExercise, CourseChapter, LearningObjectCategory
from exercise.submission_models import Submission

from .submission_sheet import filter_best_submissions
from .views import CourseResultsDataViewSet


# pylint: disable-next=too-many-arguments
def results_rows(
        view: CourseResultsDataViewSet,
        ids: list[int],
        profiles,
        exclude_list: list[str],
        revealed_ids: list[int],
        show_unofficial: bool,
        show_unconfirmed: bool,
        ) -> set[tuple[int, int, int]]:
    """
    The aggregated rows of the results table as the view builds them, keyed by the user id,
    the exercise id and the number of submissions. The mandatory exercises are filtered out
    with a separate query, so this mirrors what CourseResultsDataViewSet.serialize_profiles does.
    """
    query = view.get_submissions_query(
        ids, profiles, exclude_list, revealed_ids, show_unofficial)
    if not show_unconfirmed:
        passers = view.get_mandatory_group_passers(ids, profiles)
        query = (
            row for row in query
            if not passers.is_hidden(row['submitters__user_id'], row['exercise_id'])
        )
    return {(row['submitters__user_id'], row['exercise_id'], row['count']) for row in query}

class CourseResultsDataViewSetTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        # Make a student
        cls.student = User(username="testUser", first_name="Superb",
                            last_name="Student", email="test@aplus.com")
        cls.student.set_password("testPassword")
        cls.student.save()
        cls.student_profile = cls.student.userprofile
        cls.student_profile.student_id = "12345X"
        cls.student_profile.save()

        cls.student2 = User(username="testUser2", first_name="Superb",
                            last_name="Student", email="test@aplus.com")
        cls.student2.set_password("testPassword")
        cls.student2.save()
        cls.student_profile2 = cls.student2.userprofile
        cls.student_profile2.student_id = "12345Y"
        cls.student_profile2.save()

        # Make a course and course instance
        cls.course = Course.objects.create(
            name="test course",
            code="123456",
            url="Course-Url"
        )

        cls.today = timezone.now()
        cls.tomorrow = cls.today + timedelta(days=1)

        cls.course_instance1 = CourseInstance.objects.create(
            instance_name="Fall 2011 day 1",
            starting_time=cls.today,
            ending_time=cls.tomorrow,
            course=cls.course,
            url="T-00.1000_d1"
        )

        # Add learning object categories to course
        cls.chapter_category = LearningObjectCategory.objects.create(
            name="chapter",
            course_instance=cls.course_instance1
        )
        cls.learning_object_category1 = LearningObjectCategory.objects.create(
            name="test category 1",
            course_instance=cls.course_instance1
        )
        cls.mandatory_category1 = LearningObjectCategory.objects.create(
            name="mandatory category 1",
            confirm_the_level=True,
            course_instance=cls.course_instance1
        )

        cls.module1 = CourseModule.objects.create(
            name="module1",
            url="module1",
            course_instance=cls.course_instance1,
        )

        # Add learning objects to module1
        cls.learning_object1 = BaseExercise.objects.create(
            name="learning object 1",
            url="lo1",
            course_module=cls.module1,
            category=cls.learning_object_category1,
        )
        cls.mandatory_learning_object1 = BaseExercise.objects.create(
            name="mandatory learning object 1",
            url="mlo1",
            course_module=cls.module1,
            category=cls.mandatory_category1,
            points_to_pass=1,
        )

        # Add learning objects to module1
        cls.chapter1 = CourseChapter.objects.create(
            name="chapter 1",
            url="c1",
            course_module=cls.module1,
            category=cls.chapter_category,
        )
        cls.c1_learning_object1 = BaseExercise.objects.create(
            name="c1 learning object 1",
            url="c1lo1",
            course_module=cls.module1,
            parent=cls.chapter1,
            category=cls.learning_object_category1,
        )
        cls.c1_mandatory_learning_object1 = BaseExercise.objects.create(
            name="c1 mandatory learning object 1",
            url="c1mlo1",
            course_module=cls.module1,
            parent=cls.chapter1,
            category=cls.mandatory_category1,
            points_to_pass=1,
        )

        # Add a student to course instance
        cls.course_instance1.enroll_student(cls.student_profile.user)
        cls.course_instance1.enroll_student(cls.student_profile2.user)

    def test_invalidated_submissions_do_not_confirm_sibling_points(self) -> None:
        view = CourseResultsDataViewSet()
        view.instance = self.course_instance1

        def query(show_unconfirmed: bool) -> set[int]:
            rows = results_rows(
                view,
                [exercise.id],
                self.course_instance1.students,
                [Submission.STATUS.INVALIDATED],
                [exercise.id],
                False,
                show_unconfirmed,
            )
            return {exercise_id for _, exercise_id, _ in rows}

        for exercise, mandatory_exercise in (
            (self.learning_object1, self.mandatory_learning_object1),
            (self.c1_learning_object1, self.c1_mandatory_learning_object1),
        ):
            with self.subTest(exercise=exercise.id):
                submission = Submission.objects.create(
                    exercise=exercise, grade=1, status=Submission.STATUS.READY,
                )
                submission.submitters.add(self.student_profile)
                confirmation = Submission.objects.create(
                    exercise=mandatory_exercise, grade=2, status=Submission.STATUS.READY,
                )
                confirmation.submitters.add(self.student_profile)
                self.assertEqual(query(False), {exercise.id})

                confirmation.set_invalidated()
                confirmation.save()
                self.assertEqual(query(False), set())
                self.assertEqual(query(True), {exercise.id})

                confirmation.set_revalidated()
                confirmation.save()
                self.assertEqual(query(False), {exercise.id})

    def test_best_submissions_ignore_invalidated_final_submission(self) -> None:
        final_submission = Submission.objects.create(
            exercise=self.learning_object1, grade=2, status=Submission.STATUS.READY, force_exercise_points=True,
        )
        best_submission = Submission.objects.create(
            exercise=self.learning_object1, grade=8, status=Submission.STATUS.READY,
        )
        for submission in (final_submission, best_submission):
            submission.submitters.add(self.student_profile)

        def best_ids(include_all_submissions: bool) -> list[int]:
            submissions = list(
                Submission.objects.filter(exercise=self.learning_object1).order_by('exercise_id', 'id')
            )
            best = filter_best_submissions(submissions, {self.learning_object1.id}, include_all_submissions)
            return [submission.id for submission in best]

        for include_all_submissions in (False, True):
            with self.subTest(include_all_submissions=include_all_submissions):
                self.assertEqual(best_ids(include_all_submissions), [final_submission.id])
                final_submission.set_invalidated()
                final_submission.save()
                self.assertEqual(best_ids(include_all_submissions), [best_submission.id])
                final_submission.set_revalidated()
                final_submission.save()

    def test_best_submissions_exclude_invalidated_high_grade(self) -> None:
        ready_submission = Submission.objects.create(
            exercise=self.learning_object1, grade=8, status=Submission.STATUS.READY,
        )
        invalidated_submission = Submission.objects.create(
            exercise=self.learning_object1, grade=10, status=Submission.STATUS.READY,
        )
        for submission in (ready_submission, invalidated_submission):
            submission.submitters.add(self.student_profile)
        invalidated_submission.set_invalidated()
        invalidated_submission.save()
        revealed_ids = {self.learning_object1.id}

        for grading_mode in (BaseExercise.GRADING_MODE.BEST, BaseExercise.GRADING_MODE.LAST):
            self.learning_object1.grading_mode = grading_mode
            self.learning_object1.save()
            for force_exercise_points in (False, True):
                invalidated_submission.force_exercise_points = force_exercise_points
                invalidated_submission.save(update_fields=['force_exercise_points'])
                for include_all_submissions in (False, True):
                    with self.subTest(
                        grading_mode=grading_mode,
                        force_exercise_points=force_exercise_points,
                        include_all_submissions=include_all_submissions,
                    ):
                        submissions = list(
                            Submission.objects.filter(exercise=self.learning_object1).order_by('exercise_id', 'id')
                        )
                        best = filter_best_submissions(submissions, revealed_ids, include_all_submissions)
                        self.assertEqual([submission.id for submission in best], [ready_submission.id])
                        self.assertEqual(
                            filter_best_submissions([invalidated_submission], revealed_ids, include_all_submissions),
                            [],
                        )

    def test_get_submissions_query_unconfirmed_points(self):
        def query(unconfirmed: bool):
            return results_rows(
                view,
                ids,
                self.course_instance1.students,
                [],
                ids,
                True,
                unconfirmed,
            )

        def create_submission(user_profile, exercise, **kwargs):
            nonlocal submissions
            sub = Submission.objects.create(exercise=exercise, **kwargs)
            sub.submitters.add(user_profile)

            submissions.setdefault((user_profile.user_id, exercise.id), [0, False])
            submissions[(user_profile.user_id, exercise.id)][0] += 1

            if exercise.category.confirm_the_level and sub.grade >= exercise.points_to_pass:
                if exercise.parent is not None:
                    children = exercise.parent.children.all()
                else:
                    children = [lo for lo in exercise.course_module.learning_objects.all() if lo.parent is None]

                for c in children:
                    if (user_profile.user_id, c.id) in submissions:
                        submissions[(user_profile.user_id, c.id)][1] = True

            return (user_profile.user_id, exercise.id, 1)

        def all_submissions():
            nonlocal submissions
            return {
                (user_id, ex_id, count)
                for (user_id, ex_id), (count, confirmed) in submissions.items()
            }

        def confirmed_submissions():
            nonlocal submissions
            return {
                (user_id, ex_id, count)
                for (user_id, ex_id), (count, confirmed) in submissions.items()
                if confirmed
            }

        view = CourseResultsDataViewSet()
        view.instance = self.course_instance1

        submissions = {}

        ids = [
            self.learning_object1.id,
            self.mandatory_learning_object1.id,
            self.c1_learning_object1.id,
            self.c1_mandatory_learning_object1.id,
        ]

        create_submission(self.student_profile, exercise=self.learning_object1)
        create_submission(self.student_profile, exercise=self.c1_learning_object1)
        create_submission(self.student_profile2, exercise=self.learning_object1)
        create_submission(self.student_profile2, exercise=self.c1_learning_object1)

        self.assertEqual(query(True), all_submissions())
        self.assertEqual(query(False), confirmed_submissions())


        create_submission(self.student_profile, exercise=self.mandatory_learning_object1, grade=2)

        self.assertEqual(query(True), all_submissions())
        self.assertEqual(query(False), confirmed_submissions())


        create_submission(self.student_profile, exercise=self.c1_mandatory_learning_object1, grade=2)

        self.assertEqual(query(True), all_submissions())
        self.assertEqual(query(False), confirmed_submissions())


        create_submission(self.student_profile2, exercise=self.c1_mandatory_learning_object1, grade=0)

        self.assertEqual(query(True), all_submissions())
        self.assertEqual(query(False), confirmed_submissions())

        create_submission(self.student_profile2, exercise=self.c1_mandatory_learning_object1, grade=2)

        self.assertEqual(query(True), all_submissions())
        self.assertEqual(query(False), confirmed_submissions())


class CourseResultsDataMandatoryFilterTest(TestCase):
    """
    Submissions of an exercise group that has a mandatory (confirm the level) exercise are
    hidden from the results table until the student has passed one of the mandatory exercises
    of that group. A group is the set of exercises that share the module and the parent of an
    exercise, and the students who have passed a group are fetched with a single query per
    group, so these tests lock down which student and exercise pairs vanish from the table.
    """
    ENDPOINTS = ('bestresultsdata', 'resultsdata')

    @classmethod
    def setUpTestData(cls):
        cls.teacher = User(username="teacher", first_name="Tea", last_name="Cher", is_staff=True)
        cls.teacher.save()

        cls.course = Course.objects.create(
            name="test course",
            code="123456",
            url="Course-Url"
        )
        cls.today = timezone.now()
        cls.tomorrow = cls.today + timedelta(days=1)
        cls.course_instance = CourseInstance.objects.create(
            instance_name="Fall 2011 day 1",
            starting_time=cls.today,
            ending_time=cls.tomorrow,
            course=cls.course,
            url="T-00.1000_d1"
        )
        cls.course_instance.add_teacher(cls.teacher.userprofile)

        cls.normal_category = LearningObjectCategory.objects.create(
            name="test category",
            course_instance=cls.course_instance,
        )
        cls.mandatory_category = LearningObjectCategory.objects.create(
            name="mandatory category",
            confirm_the_level=True,
            course_instance=cls.course_instance,
        )
        cls.chapter_module = CourseModule.objects.create(
            name="chapter module",
            url="chapter-module",
            course_instance=cls.course_instance,
        )
        cls.module_module = CourseModule.objects.create(
            name="module module",
            url="module-module",
            course_instance=cls.course_instance,
        )
        cls.free_module = CourseModule.objects.create(
            name="free module",
            url="free-module",
            course_instance=cls.course_instance,
        )

        # The exercises of a chapter and the mandatory exercise of it form one group
        cls.chapter = CourseChapter.objects.create(
            name="chapter 1",
            url="c1",
            course_module=cls.chapter_module,
            category=cls.normal_category,
        )
        cls.chapter_mandatory = BaseExercise.objects.create(
            name="chapter mandatory exercise",
            url="c1-mandatory",
            course_module=cls.chapter_module,
            parent=cls.chapter,
            category=cls.mandatory_category,
            max_points=10,
            points_to_pass=5,
        )
        cls.chapter_sibling = BaseExercise.objects.create(
            name="chapter sibling exercise",
            url="c1-sibling",
            course_module=cls.chapter_module,
            parent=cls.chapter,
            category=cls.normal_category,
            max_points=10,
        )
        # Exercises without a parent form a group of the exercises of their own module
        cls.module_mandatory = BaseExercise.objects.create(
            name="module mandatory exercise",
            url="mandatory",
            course_module=cls.module_module,
            category=cls.mandatory_category,
            max_points=10,
            points_to_pass=5,
        )
        cls.module_sibling = BaseExercise.objects.create(
            name="module sibling exercise",
            url="sibling",
            course_module=cls.module_module,
            category=cls.normal_category,
            max_points=10,
        )
        cls.free_exercise = BaseExercise.objects.create(
            name="exercise without mandatory siblings",
            url="free",
            course_module=cls.free_module,
            category=cls.normal_category,
            max_points=10,
        )

        cls.students = {}
        for key in ("chapter_passer", "module_passer", "no_passer", "invalidated_passer",
                "group_member", "group_partner"):
            user = User.objects.create(
                username=f"student_{key}", first_name="Stu", last_name=f"Dent {key}")
            user.save()
            profile = user.userprofile
            profile.student_id = f"1234{key}"
            profile.organization = settings.LOCAL_ORGANIZATION
            profile.save()
            cls.course_instance.enroll_student(user)
            cls.students[key] = profile

        # Everybody answers every exercise, so that a hidden exercise cannot be mistaken for
        # an exercise that the student has simply left unanswered.
        S = cls.students
        passing = {
            "chapter_passer": {cls.chapter_mandatory: 8},
            "module_passer": {cls.module_mandatory: 6},
            "no_passer": {},
            "invalidated_passer": {cls.chapter_mandatory: 9},
        }
        for key, passed in passing.items():
            for exercise in (cls.chapter_mandatory, cls.module_mandatory):
                cls._submit(exercise, [S[key]], passed.get(exercise, 1))
            cls._submit(cls.chapter_sibling, [S[key]], 1)
            cls._submit(cls.module_sibling, [S[key]], 1)
        invalidated = Submission.objects.filter(
            exercise=cls.chapter_mandatory, submitters=S["invalidated_passer"]).first()
        invalidated.set_invalidated()
        invalidated.save()
        # A group submission passed by its submitters confirms the level for all of them
        cls.group_passing_submission = cls._submit(
            cls.module_mandatory, [S["group_member"], S["group_partner"]], 6)
        for key in ("group_member", "group_partner"):
            cls._submit(cls.chapter_mandatory, [S[key]], 1)
            cls._submit(cls.chapter_sibling, [S[key]], 1)
            cls._submit(cls.module_sibling, [S[key]], 1)
        for profile in S.values():
            cls._submit(cls.free_exercise, [profile], 1)

    @classmethod
    def _submit(cls, exercise, submitters, grade, status=Submission.STATUS.READY):
        submission = Submission.objects.create(exercise=exercise, grade=grade, status=status)
        submission.submitters.set(submitters)
        return submission

    def _rows(self, endpoint, **params):
        client = APIClient()
        client.force_authenticate(user=self.teacher)
        response = client.get(
            f'/api/v2/courses/{self.course_instance.id}/{endpoint}/', params, format='json')
        self.assertEqual(response.status_code, 200)
        return response.data

    def _has_exercise(self, rows, profile, exercise):
        row = next(row for row in rows if row['UserID'] == profile.user.id)
        return f'{exercise.id} Count' in row

    def test_unconfirmed_exercises_are_hidden(self):
        # Nobody passes both groups, so the exercises of the other group are hidden for them
        visible = {
            "chapter_passer": (self.chapter_mandatory, self.chapter_sibling),
            "module_passer": (self.module_mandatory, self.module_sibling),
            "group_member": (self.module_mandatory, self.module_sibling),
            "group_partner": (self.module_mandatory, self.module_sibling),
        }
        hidden = {
            "chapter_passer": (self.module_mandatory, self.module_sibling),
            "module_passer": (self.chapter_mandatory, self.chapter_sibling),
            "no_passer": (self.chapter_mandatory, self.chapter_sibling,
                self.module_mandatory, self.module_sibling),
            "invalidated_passer": (self.chapter_mandatory, self.chapter_sibling,
                self.module_mandatory, self.module_sibling),
            "group_member": (self.chapter_mandatory, self.chapter_sibling),
            "group_partner": (self.chapter_mandatory, self.chapter_sibling),
        }
        for endpoint in self.ENDPOINTS:
            rows = self._rows(endpoint)
            for key, exercises in visible.items():
                for exercise in exercises:
                    with self.subTest(endpoint=endpoint, student=key, exercise=exercise.id):
                        self.assertTrue(
                            self._has_exercise(rows, self.students[key], exercise),
                            f"{key} should see the submissions of {exercise}")
            for key, exercises in hidden.items():
                for exercise in exercises:
                    with self.subTest(endpoint=endpoint, student=key, exercise=exercise.id):
                        self.assertFalse(
                            self._has_exercise(rows, self.students[key], exercise),
                            f"{key} answered {exercise}, but it should be hidden as unconfirmed")

    def test_show_unconfirmed_includes_every_answered_exercise(self):
        for endpoint in self.ENDPOINTS:
            rows = self._rows(endpoint, **{'show_unconfirmed': 'true'})
            for key, profile in self.students.items():
                for exercise in (self.chapter_mandatory, self.chapter_sibling,
                        self.module_mandatory, self.module_sibling):
                    # invalidating a submission always removes it from the table
                    expected = not (key == "invalidated_passer"
                        and exercise == self.chapter_mandatory)
                    with self.subTest(endpoint=endpoint, student=key, exercise=exercise.id):
                        self.assertEqual(
                            self._has_exercise(rows, profile, exercise), expected,
                            f"{key} and {exercise} when unconfirmed points are included")

    def test_exercises_without_mandatory_siblings_are_never_hidden(self):
        rows = self._rows('bestresultsdata')
        for key, profile in self.students.items():
            with self.subTest(student=key):
                self.assertTrue(self._has_exercise(rows, profile, self.free_exercise))

    def test_group_submission_confirms_the_level_for_all_its_submitters(self):
        # Only the shared group submission passes the mandatory exercise of the module group
        self.assertEqual(
            list(self.group_passing_submission.submitters.all()),
            [self.students["group_member"], self.students["group_partner"]])
        rows = self._rows('bestresultsdata')
        for key in ("group_member", "group_partner"):
            with self.subTest(student=key):
                self.assertTrue(self._has_exercise(rows, self.students[key], self.module_sibling))

    def test_submission_count_is_not_inflated_by_group_submission_submitters(self):
        # A submission made by a group belongs to every submitter exactly once, so counting
        # the submissions of a student must not multiply the group submissions of an exercise.
        # The exercise is taken from a group without mandatory exercises because unconfirmed
        # submissions are filtered out by the same query that counts the submissions.
        profile = self.students["no_passer"]
        other = self.students["group_partner"]
        self._submit(self.free_exercise, [profile, other], 2)
        self._submit(self.free_exercise, [profile], 3)
        for endpoint in self.ENDPOINTS:
            rows = self._rows(endpoint)
            row = next(row for row in rows if row['UserID'] == profile.user.id)
            other_row = next(row for row in rows if row['UserID'] == other.user.id)
            with self.subTest(endpoint=endpoint):
                # one submission from the fixtures, the group submission and one solo submission
                self.assertEqual(row[f'{self.free_exercise.id} Count'], 3)
                # the group submission is counted only once for the other submitter, too
                self.assertEqual(other_row[f'{self.free_exercise.id} Count'], 2)

    def test_exercise_with_zero_points_to_pass_is_confirmed_by_any_submission(self):
        mandatory = BaseExercise.objects.create(
            name="zero threshold mandatory exercise",
            url="zero-mandatory",
            course_module=self.free_module,
            category=self.mandatory_category,
            max_points=10,
            points_to_pass=0,
        )
        sibling = BaseExercise.objects.create(
            name="zero threshold sibling exercise",
            url="zero-sibling",
            course_module=self.free_module,
            category=self.normal_category,
            max_points=10,
        )
        passer = self.students["chapter_passer"]
        non_submitter = self.students["module_passer"]
        self._submit(mandatory, [passer], 0)
        self._submit(sibling, [passer], 0)
        self._submit(sibling, [non_submitter], 9)
        rows = self._rows('bestresultsdata')
        self.assertTrue(self._has_exercise(rows, passer, sibling))
        self.assertFalse(self._has_exercise(rows, non_submitter, sibling))
        self.assertEqual(mandatory.points_to_pass, 0)

    def test_the_students_are_stored_per_group_not_per_exercise(self):
        # Whether a submission is shown is decided by asking which students passed the
        # mandatory group of its exercise. The answer must not grow with the number of
        # exercises, because storing the hidden exercises of every student instead needed
        # memory proportional to the students times the exercises, which is tens of
        # megabytes per request in a large course.
        view = CourseResultsDataViewSet()
        view.instance = self.course_instance
        students = self.course_instance.students
        siblings = [
            BaseExercise.objects.create(
                name=f"sibling of many {index}",
                url=f"sibling-of-many-{index}",
                course_module=self.module_module,
                category=self.normal_category,
                max_points=10,
            )
            for index in range(20)
        ]
        ids = [self.module_mandatory.id, self.module_sibling.id]
        few = view.get_mandatory_group_passers(ids, students)
        many = view.get_mandatory_group_passers(ids + [e.id for e in siblings], students)
        # Only the module group of the searched exercises is asked from the database,
        # and only the students who passed it are stored for it.
        self.assertEqual(list(few.passed_by_group), [(self.module_module.id, None)])
        self.assertEqual(
            few.passed_by_group[(self.module_module.id, None)],
            {self.students[key].user.id
                for key in ("module_passer", "group_member", "group_partner")})
        self.assertEqual(
            sum(len(passed) for passed in few.passed_by_group.values()),
            sum(len(passed) for passed in many.passed_by_group.values()),
            "the passed students must not be stored once per exercise")

        # The same information decides which submissions the table hides.
        for key in ("no_passer", "invalidated_passer", "chapter_passer"):
            for exercise in siblings:
                with self.subTest(student=key, exercise='sibling of many'):
                    self.assertTrue(many.is_hidden(self.students[key].user.id, exercise.id))
        for key in ("module_passer", "group_member", "group_partner"):
            for exercise in siblings:
                with self.subTest(student=key, exercise='sibling of many'):
                    self.assertFalse(many.is_hidden(self.students[key].user.id, exercise.id))
        other_group_exercises = (self.chapter_mandatory, self.chapter_sibling, self.free_exercise)
        for exercise in other_group_exercises:
            with self.subTest(exercise=exercise.id):
                # an exercise that was not searched for has no group, and the exercises
                # of the free module have no mandatory siblings at all
                self.assertFalse(
                    many.is_hidden(self.students["no_passer"].user.id, exercise.id))

    def test_submission_that_is_not_shown_still_confirms_the_level(self):
        # A passing submission of a mandatory exercise confirms the level even if the
        # submission itself is not included in the results table. This is how it has always
        # worked, because the confirmation does not respect the excluded submission statuses.
        user = User.objects.create(username="student_error_passer", first_name="Err", last_name="Or")
        user.save()
        profile = user.userprofile
        profile.student_id = "1234err"
        profile.organization = settings.LOCAL_ORGANIZATION
        profile.save()
        self.course_instance.enroll_student(user)
        self._submit(self.module_mandatory, [profile], 7, status=Submission.STATUS.ERROR)
        self._submit(self.module_sibling, [profile], 1)
        self._submit(self.chapter_mandatory, [profile], 1)
        self._submit(self.chapter_sibling, [profile], 1, status=Submission.STATUS.UNOFFICIAL)
        rows = self._rows('bestresultsdata')
        self.assertFalse(self._has_exercise(rows, profile, self.module_mandatory))
        self.assertTrue(self._has_exercise(rows, profile, self.module_sibling))
        self.assertFalse(self._has_exercise(rows, profile, self.chapter_mandatory))
        self.assertFalse(self._has_exercise(rows, profile, self.chapter_sibling))

class CourseResultsDataPointsTest(TestCase):
    """
    The points that the results table shows, and how the "Include unofficial points" and
    "Include unconfirmed points" options of the results page change them.

    The submissions are graded through the normal path of the submission model, so their
    status is decided by the exercise and its module as it is when a student submits an
    answer. A category that accepts unofficial answers keeps the answers submitted after
    the deadline of the module, and answers beyond the submission limit of an exercise are
    kept as well, but in both cases their points become unofficial. An answer given in the
    late submission window is the third kind: it is official, but it loses the late
    submission penalty. These tests lock down that the points are not mixed up: hiding the
    unofficial points may neither raise nor lower the official points, a late submission is
    not an unofficial one, and the points of the hidden unconfirmed exercises of a
    mandatory group may not contribute to the totals of a row either.
    """
    ENDPOINTS = ('bestresultsdata', 'resultsdata')

    @classmethod
    def setUpTestData(cls):
        cls.teacher = User(
            username="points_teacher", first_name="Poin", last_name="Ts", is_staff=True)
        cls.teacher.save()

        cls.course = Course.objects.create(
            name="points course",
            code="234567",
            url="Points-Url"
        )
        cls.now = timezone.now()
        cls.hour_later = cls.now + timedelta(hours=1)
        cls.one_day_later = cls.now + timedelta(days=1)
        cls.two_days_later = cls.now + timedelta(days=2)
        cls.yesterday = cls.now - timedelta(days=1)
        cls.two_days_ago = cls.now - timedelta(days=2)
        cls.three_days_ago = cls.now - timedelta(days=3)
        cls.tomorrow = cls.now + timedelta(days=1)
        cls.course_instance = CourseInstance.objects.create(
            instance_name="Spring 2012 day 1",
            starting_time=cls.three_days_ago,
            ending_time=cls.now + timedelta(days=30),
            course=cls.course,
            url="T-00.2000_d1"
        )
        cls.course_instance.add_teacher(cls.teacher.userprofile)

        cls.normal_category = LearningObjectCategory.objects.create(
            name="normal category",
            course_instance=cls.course_instance,
        )
        # A category that accepts unofficial submits keeps the answers that are submitted
        # after the deadline, but their points are unofficial
        cls.unofficial_category = LearningObjectCategory.objects.create(
            name="unofficial category",
            accept_unofficial_submits=True,
            course_instance=cls.course_instance,
        )
        cls.mandatory_category = LearningObjectCategory.objects.create(
            name="mandatory category",
            confirm_the_level=True,
            course_instance=cls.course_instance,
        )

        cls.open_module = CourseModule.objects.create(
            name="open module",
            url="open-module",
            course_instance=cls.course_instance,
            opening_time=cls.yesterday,
            closing_time=cls.tomorrow,
        )
        cls.closed_module = CourseModule.objects.create(
            name="closed module",
            url="closed-module",
            course_instance=cls.course_instance,
            opening_time=cls.three_days_ago,
            closing_time=cls.two_days_ago,
            late_submissions_allowed=False,
        )
        cls.late_module = CourseModule.objects.create(
            name="late module",
            url="late-module",
            course_instance=cls.course_instance,
            opening_time=cls.three_days_ago,
            closing_time=cls.two_days_ago,
            late_submissions_allowed=True,
            late_submission_deadline=cls.tomorrow,
            late_submission_penalty=0.5,
        )
        cls.mandatory_module = CourseModule.objects.create(
            name="mandatory module",
            url="mandatory-module",
            course_instance=cls.course_instance,
            opening_time=cls.three_days_ago,
            closing_time=cls.two_days_ago,
            late_submissions_allowed=False,
        )

        cls.official_exercise = BaseExercise.objects.create(
            name="official exercise",
            url="official",
            course_module=cls.open_module,
            category=cls.normal_category,
            max_points=10,
            points_to_pass=5,
        )
        # Every answer of this exercise is submitted after the deadline of the module
        cls.late_by_deadline_exercise = BaseExercise.objects.create(
            name="exercise answered after the deadline",
            url="late-by-deadline",
            course_module=cls.closed_module,
            category=cls.unofficial_category,
            max_points=10,
            points_to_pass=5,
        )
        # The second answer of this exercise exceeds its submission limit, so it is kept as
        # an unofficial answer even though the module is still open
        cls.over_limit_exercise = BaseExercise.objects.create(
            name="exercise with a submission limit",
            url="over-limit",
            course_module=cls.open_module,
            category=cls.unofficial_category,
            max_points=10,
            points_to_pass=5,
            max_submissions=1,
        )
        cls.late_exercise = BaseExercise.objects.create(
            name="exercise of the late submission window",
            url="late-window",
            course_module=cls.late_module,
            category=cls.normal_category,
            max_points=10,
            points_to_pass=5,
        )
        # In the LAST grading mode the points of the last submission are the points of the
        # exercise, so the unofficial answers of the exercise decide the result when they
        # are included
        cls.last_mode_exercise = BaseExercise.objects.create(
            name="exercise with the last grading mode",
            url="last-mode",
            course_module=cls.closed_module,
            category=cls.unofficial_category,
            max_points=10,
            points_to_pass=5,
            grading_mode=BaseExercise.GRADING_MODE.LAST,
        )
        cls.mandatory_exercise = BaseExercise.objects.create(
            name="mandatory exercise",
            url="mandatory",
            course_module=cls.mandatory_module,
            category=cls.mandatory_category,
            max_points=10,
            points_to_pass=5,
        )
        cls.group_exercise = BaseExercise.objects.create(
            name="sibling of the mandatory exercise",
            url="group",
            course_module=cls.mandatory_module,
            category=cls.normal_category,
            max_points=10,
        )
        cls.limit_module = CourseModule.objects.create(
            name="limited mandatory module",
            url="limited-mandatory-module",
            course_instance=cls.course_instance,
            opening_time=cls.three_days_ago,
            closing_time=cls.two_days_ago,
            late_submissions_allowed=False,
        )
        # A passing answer beyond the submission limit of the mandatory exercise is unofficial
        cls.limit_mandatory = BaseExercise.objects.create(
            name="mandatory exercise with a submission limit",
            url="limit-mandatory",
            course_module=cls.limit_module,
            category=cls.mandatory_category,
            max_points=10,
            points_to_pass=5,
            max_submissions=1,
        )
        cls.limit_sibling = BaseExercise.objects.create(
            name="sibling of the limited mandatory exercise",
            url="limit-sibling",
            course_module=cls.limit_module,
            category=cls.normal_category,
            max_points=10,
        )

        cls.students = {}
        keys = ("official", "unofficial", "over_limit", "late", "last_mode",
            "mandatory_passer", "mandatory_failer", "unofficial_mandatory_passer")
        for index, key in enumerate(keys):
            user = User.objects.create(
                username=f"points_student_{key}", first_name="Stu", last_name=f"Dent {key}")
            user.save()
            profile = user.userprofile
            profile.student_id = f"2345{index:02d}"
            profile.organization = settings.LOCAL_ORGANIZATION
            profile.save()
            cls.course_instance.enroll_student(user)
            cls.students[key] = profile

        S = cls.students
        cls.official_submission = cls._submit(S["official"], cls.official_exercise, 4, cls.now)
        # two unofficial answers, the best of them is better than any official answer
        cls.deadline_submissions = [
            cls._submit(S["unofficial"], cls.late_by_deadline_exercise, 6, cls.one_day_later),
            cls._submit(S["unofficial"], cls.late_by_deadline_exercise, 9, cls.two_days_later),
        ]
        # the first answer is official, the second one exceeds the submission limit
        cls.over_limit_official = cls._submit(S["over_limit"], cls.over_limit_exercise, 3, cls.now)
        cls.over_limit_unofficial = cls._submit(
            S["over_limit"], cls.over_limit_exercise, 10, cls.hour_later)
        cls.late_submission = cls._submit(S["late"], cls.late_exercise, 10, cls.yesterday)
        # the last answer is unofficial and worse than the first one
        cls.last_first = cls._submit(S["last_mode"], cls.last_mode_exercise, 8, cls.yesterday)
        cls.last_second = cls._submit(S["last_mode"], cls.last_mode_exercise, 3, cls.one_day_later)
        cls._submit(S["mandatory_passer"], cls.mandatory_exercise, 6, cls.yesterday)
        cls._submit(S["mandatory_passer"], cls.group_exercise, 7, cls.yesterday)
        # the failing answer of the mandatory exercise hides the sibling exercise
        cls._submit(S["mandatory_failer"], cls.mandatory_exercise, 1, cls.yesterday)
        cls._submit(S["mandatory_failer"], cls.group_exercise, 7, cls.yesterday)
        # the passing answer of the limited mandatory exercise exceeds its submission limit
        cls._submit(S["unofficial_mandatory_passer"], cls.limit_mandatory, 1, cls.yesterday)
        cls.limit_passer_submission = cls._submit(
            S["unofficial_mandatory_passer"], cls.limit_mandatory, 6, cls.hour_later)
        cls._submit(S["unofficial_mandatory_passer"], cls.limit_sibling, 5, cls.yesterday)

    @classmethod
    def _submit(cls, profile, exercise, points, when):
        """Grade a submission of the exercise as if the student had submitted an answer"""
        submission = Submission.objects.create(exercise=exercise)
        submission.submitters.set([profile])
        submission.submission_time = when
        submission.save()
        submission.set_points(points, exercise.max_points)
        submission.set_ready()
        submission.save()
        return submission

    def _rows(self, endpoint, **params):
        client = APIClient()
        client.force_authenticate(user=self.teacher)
        response = client.get(
            f'/api/v2/courses/{self.course_instance.id}/{endpoint}/', params, format='json')
        self.assertEqual(response.status_code, 200)
        return response.data

    def _for_student(self, rows, profile):
        return next(row for row in rows if row['UserID'] == profile.user.id)

    def _points(self, rows, profile, exercise):
        return self._for_student(rows, profile).get(f'{exercise.id} Total')

    def _count(self, rows, profile, exercise):
        return self._for_student(rows, profile).get(f'{exercise.id} Count')

    def _totals(self, rows, profile):
        row = self._for_student(rows, profile)
        return (row.get('Count', 0), row.get('Total', 0))

    def test_fixture_made_the_expected_submission_statuses(self):
        # The tests below only mean something if the submissions really got the statuses
        # that the results page distinguishes between
        self.assertEqual(self.official_submission.status, Submission.STATUS.READY)
        self.assertEqual(self.late_submission.status, Submission.STATUS.READY)
        self.assertAlmostEqual(self.late_submission.late_penalty_applied, 0.5)
        for submission in self.deadline_submissions + [self.last_first, self.last_second]:
            self.assertEqual(submission.status, Submission.STATUS.UNOFFICIAL)
            self.assertEqual(submission.unofficial_submission_type,
                Submission.UNOFFICAL_SUBMISSION_TYPE.DEADLINE_PASSED)
        self.assertEqual(self.over_limit_official.status, Submission.STATUS.READY)
        self.assertEqual(self.over_limit_unofficial.status, Submission.STATUS.UNOFFICIAL)
        self.assertEqual(self.over_limit_unofficial.unofficial_submission_type,
            Submission.UNOFFICAL_SUBMISSION_TYPE.LIMIT_EXCEEDED)
        self.assertEqual(self.limit_passer_submission.status, Submission.STATUS.UNOFFICIAL)
        self.assertEqual(self.limit_passer_submission.grade, 6)

    def test_official_points_are_shown_without_any_options(self):
        student = self.students["official"]
        for endpoint in self.ENDPOINTS:
            for params in ({}, {'show_unofficial': 'true'}, {'show_unconfirmed': 'true'}):
                rows = self._rows(endpoint, **params)
                with self.subTest(endpoint=endpoint, params=params):
                    self.assertEqual(self._count(rows, student, self.official_exercise), 1)
                    self.assertEqual(self._points(rows, student, self.official_exercise), 4)
                    self.assertEqual(self._totals(rows, student), (1, 4))

    def test_unofficial_points_are_only_shown_when_they_are_asked_for(self):
        student = self.students["unofficial"]
        for endpoint in self.ENDPOINTS:
            hidden = self._rows(endpoint)
            shown = self._rows(endpoint, **{'show_unofficial': 'true'})
            with self.subTest(endpoint=endpoint):
                # an exercise with only unofficial answers is not in the table at all, so
                # it cannot be mistaken for an exercise that the student scored with zero
                self.assertEqual(self._count(hidden, student, self.late_by_deadline_exercise), None)
                self.assertEqual(self._points(hidden, student, self.late_by_deadline_exercise), None)
                self.assertEqual(self._totals(hidden, student), (0, 0))
                self.assertEqual(self._count(shown, student, self.late_by_deadline_exercise), 2)
                self.assertEqual(self._points(shown, student, self.late_by_deadline_exercise), 9)
                self.assertEqual(self._totals(shown, student), (2, 9))

    def test_unofficial_points_do_not_change_the_official_points_of_an_exercise(self):
        # The unofficial answer of the exercise is better than the official one, so using it
        # by mistake would double the points of the student
        student = self.students["over_limit"]
        for endpoint in self.ENDPOINTS:
            hidden = self._rows(endpoint)
            shown = self._rows(endpoint, **{'show_unofficial': 'true'})
            with self.subTest(endpoint=endpoint):
                self.assertEqual(self._count(hidden, student, self.over_limit_exercise), 1)
                self.assertEqual(self._points(hidden, student, self.over_limit_exercise), 3)
                self.assertEqual(self._totals(hidden, student), (1, 3))
                self.assertEqual(self._count(shown, student, self.over_limit_exercise), 2)
                self.assertEqual(self._points(shown, student, self.over_limit_exercise), 10)
                self.assertEqual(self._totals(shown, student), (2, 10))

    def test_late_submission_points_are_official_points(self):
        # The answer was given in the late submission window, so it lost half of its points,
        # but it is official and shown without the unofficial points option
        student = self.students["late"]
        self.assertEqual(self.late_submission.grade, 5)
        for endpoint in self.ENDPOINTS:
            for params in ({}, {'show_unofficial': 'true'}):
                rows = self._rows(endpoint, **params)
                with self.subTest(endpoint=endpoint, params=params):
                    self.assertEqual(self._count(rows, student, self.late_exercise), 1)
                    self.assertEqual(self._points(rows, student, self.late_exercise), 5)
                    self.assertEqual(self._totals(rows, student), (1, 5))

    def test_last_grading_mode_uses_the_last_submission_of_the_shown_statuses(self):
        # Both answers of the exercise are unofficial and the last of them is the worse one,
        # so the grading mode and the unofficial points option together decide the points
        student = self.students["last_mode"]
        hidden = self._rows('bestresultsdata')
        self.assertEqual(self._count(hidden, student, self.last_mode_exercise), None)
        self.assertEqual(self._totals(hidden, student), (0, 0))
        for endpoint, expected in (('bestresultsdata', 8), ('resultsdata', 3)):
            rows = self._rows(endpoint, **{'show_unofficial': 'true'})
            with self.subTest(endpoint=endpoint):
                self.assertEqual(self._count(rows, student, self.last_mode_exercise), 2)
                self.assertEqual(self._points(rows, student, self.last_mode_exercise), expected)
                self.assertEqual(self._totals(rows, student), (2, expected))

    def test_unconfirmed_points_may_not_contribute_to_the_totals(self):
        # The sibling of the mandatory exercise was answered with 7 points, but it is hidden
        # from a student who has not passed the mandatory exercise of its group
        passed = self.students["mandatory_passer"]
        failed = self.students["mandatory_failer"]
        for endpoint in self.ENDPOINTS:
            rows = self._rows(endpoint)
            with self.subTest(endpoint=endpoint):
                self.assertEqual(self._points(rows, passed, self.mandatory_exercise), 6)
                self.assertEqual(self._points(rows, passed, self.group_exercise), 7)
                self.assertEqual(self._totals(rows, passed), (2, 13))
                # nobody has passed the mandatory exercise of the group, so all the answers
                # of the group are hidden, including the mandatory exercise itself
                self.assertEqual(self._points(rows, failed, self.mandatory_exercise), None)
                self.assertEqual(self._count(rows, failed, self.mandatory_exercise), None)
                self.assertEqual(self._points(rows, failed, self.group_exercise), None)
                self.assertEqual(self._totals(rows, failed), (0, 0))
            rows = self._rows(endpoint, **{'show_unconfirmed': 'true'})
            with self.subTest(endpoint=endpoint, show_unconfirmed=True):
                self.assertEqual(self._points(rows, failed, self.mandatory_exercise), 1)
                self.assertEqual(self._points(rows, failed, self.group_exercise), 7)
                self.assertEqual(self._totals(rows, failed), (2, 8))

    def test_unofficial_passing_answer_confirms_the_level_of_its_group(self):
        # The answer that passes the mandatory exercise was unofficial and its points are
        # hidden from the table, but it still confirms the level, so the sibling exercise of
        # the group is shown. The earlier answer of the same exercise is official, so it is
        # shown with its own points, which are not the points of the unofficial answer.
        student = self.students["unofficial_mandatory_passer"]
        for endpoint in self.ENDPOINTS:
            hidden = self._rows(endpoint)
            with self.subTest(endpoint=endpoint):
                self.assertEqual(self._count(hidden, student, self.limit_mandatory), 1)
                self.assertEqual(self._points(hidden, student, self.limit_mandatory), 1)
                self.assertEqual(self._points(hidden, student, self.limit_sibling), 5)
                self.assertEqual(self._totals(hidden, student), (2, 6))
            shown = self._rows(endpoint, **{'show_unofficial': 'true'})
            with self.subTest(endpoint=endpoint, show_unofficial=True):
                self.assertEqual(self._count(shown, student, self.limit_mandatory), 2)
                self.assertEqual(self._points(shown, student, self.limit_mandatory), 6)
                self.assertEqual(self._totals(shown, student), (3, 11))

    def test_point_annotations_ignore_unofficial_submissions_without_the_query(self):
        # The results table removes the unofficial submissions with the query that fetches
        # the rows, but the point annotations are used by other code as well, so they must
        # honour the include_unofficial parameter on their own. Here the submissions of the
        # exercise are aggregated without excluding any status from the query.
        student = self.students["over_limit"]
        last_student = self.students["last_mode"]
        for annotator in ('annotate_submitter_points', 'annotate_best_submitter_points'):
            def total(profile, exercise, include_unofficial, annotator=annotator):
                rows = (
                    Submission.objects
                    .filter(exercise=exercise, submitters=profile)
                    .values('submitters__user_id', 'exercise_id')
                    .annotate(count=Count('id'))
                )
                rows = getattr(rows, annotator)('total', None, include_unofficial)
                self.assertEqual(len(rows), 1)
                return (rows[0]['count'], rows[0]['total'])
            with self.subTest(annotator=annotator, exercise="official and unofficial"):
                # the unofficial answer is the better one of the exercise
                self.assertEqual(total(student, self.over_limit_exercise, False), (2, 3))
                self.assertEqual(total(student, self.over_limit_exercise, True), (2, 10))
            with self.subTest(annotator=annotator, exercise="last grading mode"):
                # both answers are unofficial, the last of them is the worse one
                expected_last = 8 if annotator == 'annotate_best_submitter_points' else 3
                self.assertEqual(total(last_student, self.last_mode_exercise, False), (2, 0))
                self.assertEqual(total(last_student, self.last_mode_exercise, True),
                    (2, expected_last))

    def test_the_last_submission_is_looked_for_only_when_it_is_needed(self):
        # The points of an exercise graded in the LAST mode are the points of the last
        # submission, which is fetched with a subquery that the database runs separately for
        # every row of the result. Running it for a course without any such exercise is pure
        # waste and takes seconds in a large course, so the annotation must add it only when
        # the submissions of the queryset include an exercise of that mode. The points of an
        # exercise of the BEST mode must not change when such an exercise is included.
        student = self.students["over_limit"]
        last_student = self.students["last_mode"]

        def annotate(profiles, exercises, include_unofficial):
            rows = (
                Submission.objects
                .filter(submitters__in=profiles, exercise__in=exercises)
                .values('submitters__user_id', 'exercise_id')
                .annotate(count=Count('id'))
            )
            with CaptureQueriesContext(connection) as context:
                rows = list(rows.annotate_submitter_points('total', None, include_unofficial).order_by())
            # The first query only checks the grading modes and the second fetches the rows
            self.assertEqual(len(context.captured_queries), 2)
            totals = {
                (row['submitters__user_id'], row['exercise_id']): row['total']
                for row in rows
            }
            return totals, context.captured_queries[-1]['sql']

        with self.subTest(exercises="only the best grading mode"):
            totals, sql = annotate([student, last_student], [self.over_limit_exercise], True)
            self.assertEqual(totals[(student.user_id, self.over_limit_exercise.id)], 10)
            self.assertNotIn('DESC', sql)

        with self.subTest(exercises="the last grading mode included"):
            totals, sql = annotate(
                [student, last_student],
                [self.over_limit_exercise, self.last_mode_exercise],
                True,
            )
            self.assertEqual(totals[(student.user_id, self.over_limit_exercise.id)], 10)
            self.assertEqual(totals[(last_student.user_id, self.last_mode_exercise.id)], 3)
            self.assertIn('DESC', sql)
