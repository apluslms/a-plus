from datetime import timedelta

from django.conf import settings
from django.test import TestCase
from django.contrib.auth.models import User
from django.utils import timezone

from rest_framework.test import APIClient

from course.models import Course, CourseInstance, CourseModule
from exercise.models import BaseExercise, CourseChapter, LearningObjectCategory
from exercise.submission_models import Submission

from .submission_sheet import filter_best_submissions
from .views import CourseResultsDataViewSet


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
        hidden = view.get_hidden_mandatory_exercises(ids, profiles)
        query = (
            row for row in query
            if row['exercise_id'] not in hidden.get(row['submitters__user_id'], ())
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
            for exercise, grade in ((cls.chapter_mandatory, 1), (cls.module_mandatory, 1)):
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
