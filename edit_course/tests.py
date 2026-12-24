from datetime import datetime, timedelta
from json import dumps
from unittest.mock import patch
from zoneinfo import ZoneInfo
from django.test import override_settings
from requests import Response
from requests.exceptions import HTTPError
from django.utils import timezone
from django.utils.translation import override as translation_override
from course.models import CourseInstance
from exercise.models import BaseExercise, RevealRule, Submission
from edit_course.course_forms import CourseModuleForm
from lib.testdata import CourseTestCase


class CourseModuleEditTest(CourseTestCase):

    def test_early_bonus_decay_steps_field(self):
        self.assertEqual(self.module.early_bonus_decay_steps, 1)
        with translation_override('en'):
            default_form = CourseModuleForm(instance=self.module)
        self.assertEqual(default_form['early_bonus_decay_steps'].initial, 1)

        self.module.early_bonus_decay_steps = 8
        with translation_override('en'):
            form = CourseModuleForm(instance=self.module)
        self.assertEqual(form['early_bonus_decay_steps'].initial, 8)
        self.assertNotIn('required', form.fields['early_bonus_decay_steps'].widget.attrs)
        self.assertNotIn('title', form.fields['early_bonus_decay_steps'].widget.attrs)

    def test_decay_steps_placeholder_is_translated(self):
        self.client.login(username='testTeacher', password='testPassword')
        url = self.instance.get_url('model-edit', model='module', id=self.module.id)

        for language, placeholder in (('en', 'Steps'), ('fi', 'Portaat')):
            with self.subTest(language=language), translation_override(language):
                response = self.client.get(url, {'hl': language})
                self.assertContains(response, f'placeholder="{placeholder}"')

    def test_submission_bonus_and_penalty_steps(self):
        form = CourseModuleForm(instance=self.module)

        self.assertEqual(form.fields['early_submission_bonus'].widget.attrs['step'], 'any')
        self.assertEqual(form.fields['late_submission_penalty'].widget.attrs['step'], 'any')

    def test_inactive_schedule_fields_are_optional_and_keep_existing_values(self):
        self.module.early_submission_bonus_in_use = False
        self.module.late_submissions_allowed = False
        preserved_values = {
            'early_submission_deadline': self.module.early_submission_deadline,
            'early_submission_bonus': self.module.early_submission_bonus,
            'late_submission_deadline': self.module.late_submission_deadline,
            'late_submission_penalty': self.module.late_submission_penalty,
        }

        form = CourseModuleForm(
            data={
                'early_submission_bonus_in_use': '',
                'late_submissions_allowed': '',
            },
            instance=self.module,
        )
        for field_name in preserved_values:
            self.assertFalse(form.fields[field_name].required)

        form.full_clean()
        for field_name, expected_value in preserved_values.items():
            with self.subTest(field=field_name):
                self.assertNotIn(field_name, form.errors)
                self.assertEqual(form.cleaned_data[field_name], expected_value)

        active_form = CourseModuleForm(
            data={
                'early_submission_bonus_in_use': 'on',
                'late_submissions_allowed': 'on',
            },
            instance=self.module,
        )
        for field_name in preserved_values:
            self.assertTrue(active_form.fields[field_name].required)
        self.assertTrue(active_form.fields['early_bonus_decay_steps'].required)

    def test_inactive_schedule_fields_remain_populated_on_invalid_rerender(self):
        self.client.login(username='testTeacher', password='testPassword')
        # Note: 2026-03-29 is Europe/Helsinki spring-forward day (UTC+2 -> UTC+3).
        closing = datetime(2026, 3, 20, 21, 59, 59, tzinfo=ZoneInfo('UTC'))
        self.module.opening_time = closing - timedelta(days=5)
        self.module.early_submission_bonus_in_use = False
        self.module.early_submission_bonus = 0.25
        self.module.early_submission_deadline = closing - timedelta(days=1)
        self.module.early_bonus_decay_steps = 6
        self.module.closing_time = closing
        self.module.late_submissions_allowed = False
        self.module.late_submission_deadline = closing + timedelta(days=1)
        self.module.late_submission_penalty = 0.4
        self.module.save()

        url = self.instance.get_url('model-edit', model='module', id=self.module.id)
        with timezone.override(ZoneInfo('Europe/Helsinki')):
            # Omit disabled bonus/late inputs and trigger a validation error via empty name.
            response = self.client.post(url, {
                'status': self.module.status,
                'order': self.module.order,
                'url': self.module.url,
                'name': '',
                'points_to_pass': 0,
                'opening_time': '2026-03-15T23:59:59',
                'closing_time': '2026-03-20T23:59:59',
                'model_solution-trigger': 'manual',
            })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value="2026-03-19T23:59:59"')
        self.assertContains(response, 'value="0.25"')
        self.assertContains(response, 'value="6"')
        self.assertContains(response, 'value="2026-03-21T23:59:59"')
        self.assertContains(response, 'value="0.4"')

    def test_saving_other_changes_preserves_inactive_cutoffs_in_a_dst_overlap(self):
        self.client.force_login(self.teacher)
        zone = ZoneInfo('Europe/Helsinki')
        first_cutoff = datetime(2026, 10, 25, 0, 30, 0, 123456, tzinfo=ZoneInfo('UTC'))
        second_cutoff = first_cutoff + timedelta(hours=1)
        self.module.early_submission_bonus_in_use = False
        self.module.early_submission_deadline = first_cutoff
        self.module.late_submissions_allowed = False
        self.module.late_submission_deadline = second_cutoff
        self.module.save()

        url = self.instance.get_url('model-edit', model='module', id=self.module.id)
        with timezone.override(zone):
            response = self.client.post(url, {
                'status': self.module.status,
                'order': self.module.order,
                'url': self.module.url,
                'name': 'New name',
                'points_to_pass': self.module.points_to_pass,
                'opening_time': '2026-10-24T08:00:00',
                'closing_time': '2026-10-26T16:00:00',
                'model_solution-trigger': RevealRule.TRIGGER.MANUAL.value,
            })
        self.assertEqual(response.status_code, 302, response.context['form'].errors if response.context else None)
        self.module.refresh_from_db()
        self.assertEqual(self.module.name, 'New name')
        self.assertEqual(self.module.early_submission_deadline, first_cutoff)
        self.assertEqual(self.module.late_submission_deadline, second_cutoff)

    def test_active_early_bonus_decay_steps_invalid_input_is_not_overwritten(self):
        self.module.early_submission_bonus_in_use = True
        self.module.early_bonus_decay_steps = 4
        self.module.save()

        for raw_steps in ('', 'abc', '-1'):
            with self.subTest(raw_steps=raw_steps):
                form = CourseModuleForm(
                    data={
                        'early_submission_bonus_in_use': 'on',
                        'early_submission_bonus': '0.2',
                        'early_submission_deadline': '2026-03-27T23:59:59',
                        'early_bonus_decay_steps': raw_steps,
                    },
                    instance=self.module,
                )
                form.full_clean()
                self.assertIn('early_bonus_decay_steps', form.errors)
                self.assertNotIn('early_bonus_decay_steps', form.cleaned_data)

    def test_non_schedule_edit_model_keeps_horizontal_layout(self):
        self.client.login(username='testTeacher', password='testPassword')
        url = self.instance.get_url('model-edit', model='category', id=self.category.id)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'col-sm-2 col-form-label')

    def test_other_module_schedule_datetimes_use_current_timezone(self):
        source = self.module2
        source_time = datetime(2026, 1, 15, 21, 0, tzinfo=ZoneInfo('UTC'))
        datetime_fields = (
            'reading_opening_time',
            'opening_time',
            'early_submission_deadline',
            'closing_time',
            'late_submission_deadline',
        )
        for field_name in datetime_fields:
            setattr(source, field_name, source_time)
        source.save()

        with timezone.override(ZoneInfo('Europe/Helsinki')):
            form = CourseModuleForm(instance=self.module)

        schedule = next(
            schedule for schedule in form.other_module_schedules
            if schedule['id'] == source.id
        )
        for field_name in datetime_fields:
            with self.subTest(field=field_name):
                self.assertEqual(
                    schedule[field_name].strftime('%Y-%m-%dT%H:%M'),
                    '2026-01-15T23:00',
                )
                self.assertEqual(schedule[field_name].utcoffset(), timedelta(hours=2))

    def test_schedule_widgets_preserve_seconds(self):
        self.client.login(username='testTeacher', password='testPassword')
        closing = datetime(2026, 3, 28, 21, 59, 59, tzinfo=ZoneInfo('UTC'))
        self.module.opening_time = closing - timedelta(days=5)
        self.module.early_submission_bonus_in_use = True
        self.module.early_submission_bonus = 0.2
        self.module.early_submission_deadline = closing - timedelta(days=1)
        self.module.closing_time = closing
        self.module.late_submissions_allowed = True
        self.module.late_submission_deadline = closing + timedelta(days=1)
        self.module.save()

        url = self.instance.get_url('model-edit', model='module', id=self.module.id)
        with timezone.override(ZoneInfo('Europe/Helsinki')):
            response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value="2026-03-28T23:59:59"')
        self.assertContains(response, 'value="2026-03-27T23:59:59"')

    def test_edit_page_includes_early_submission_deadline(self):
        self.client.login(username='testTeacher', password='testPassword')
        url = self.instance.get_url(
            'model-edit',
            model='module',
            id=self.module.id,
        )

        with timezone.override(ZoneInfo('America/St_Johns')):
            response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-time-zone="America/St_Johns"')
        self.assertContains(response, '"decayTiers":')
        head, _, body = response.content.partition(b'</head>')
        self.assertNotIn(b'</div>', head)
        for control in (b'id="module-schedule-charts"', b'id="module-schedule-copy"'):
            self.assertNotIn(control, head)
            self.assertIn(control, body)
        for field_name in (
            'early_submission_deadline',
            'early_submission_bonus_in_use',
            'early_submission_bonus',
            'early_bonus_decay_steps',
        ):
            self.assertContains(response, f'name="{field_name}"')
        self.assertEqual(
            response.context['form'].fields['early_submission_bonus_in_use'].widget.input_type,
            'checkbox',
        )
        schedule_fields = response.context['form'].get_fieldsets()[-1]['fields']
        flattened = []
        for field in schedule_fields:
            if hasattr(field, 'name'):
                flattened.append(field.name)
            elif isinstance(field, dict):
                # A bordered group: iterate its fields, flattening nested
                # field lists as well.
                for subfield in field['fields']:
                    if hasattr(subfield, 'name'):
                        flattened.append(subfield.name)
                    else:
                        flattened.extend(f.name for f in subfield)
            else:
                flattened.extend(f.name for f in field)
        self.assertEqual(
            flattened,
            [
                'reading_opening_in_use',
                'reading_opening_time',
                'opening_time',
                'early_submission_bonus_in_use',
                'early_submission_bonus',
                'early_submission_deadline',
                'early_bonus_decay_steps',
                'closing_time',
                'late_submissions_allowed',
                'late_submission_penalty',
                'late_submission_deadline',
            ],
        )


class CourseCloneTest(CourseTestCase):

    def test_course_clone(self):

        instance = CourseInstance.objects.get(id=1)
        instance.add_assistant(self.user.userprofile)
        instance_url = instance.url
        course_name = instance.course.name
        visible = instance.visible_to_students
        teacher_names = self._as_id(instance.teachers.all())
        assistant_names = self._as_id(instance.assistants.all())

        url = instance.get_url('course-clone')
        self.client.login(username='testTeacher', password='testPassword')

        # Full clone
        response = self.client.post(url, {
            'url': 'another1',
            'instance_name': 'instance1',
            'teachers': True,
            'assistants': True,
            'menuitems': True,
            'usertags': True,
            'key_year': 2022,
            'key_month': 'Test',
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        stripped_content = response.content.decode("utf-8").replace("modal-submit-error alert alert-danger", "")
        self.assertNotIn("alert alert-danger", stripped_content)
        self.assertIn("alert alert-success", stripped_content)

        # Partial clone
        response = self.client.post(url, {
            'url': 'another2',
            'instance_name': 'instance2',
            'teachers': True,
            'assistants': False,
            'menuitems': False,
            'usertags': False,
            'key_year': 2022,
            'key_month': 'Test',
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        stripped_content = response.content.decode("utf-8").replace("modal-submit-error alert alert-danger", "")
        self.assertNotIn("alert alert-danger", stripped_content)
        self.assertIn("alert alert-success", stripped_content)

        instance = CourseInstance.objects.get(id=1)
        self.assertEqual(instance.url, instance_url)
        self.assertEqual(instance.course.name, course_name)
        self.assertEqual(instance.visible_to_students, visible)
        self.assertEqual(self._as_id(instance.teachers.all()), teacher_names)
        self.assertEqual(self._as_id(instance.assistants.all()), assistant_names)

        # Check the full clone
        new_instance_1 = CourseInstance.objects.get(course=instance.course, url="another1")
        self.assertEqual(new_instance_1.course.name, course_name)
        self.assertEqual(new_instance_1.instance_name, "instance1")
        self.assertFalse(new_instance_1.visible_to_students)
        self.assertEqual(self._as_id(new_instance_1.teachers.all()), teacher_names)
        self.assertEqual(self._as_id(new_instance_1.assistants.all()), assistant_names)

        # Check the partial clone
        new_instance_2 = CourseInstance.objects.get(course=instance.course, url="another2")
        self.assertEqual(new_instance_2.course.name, course_name)
        self.assertEqual(new_instance_2.instance_name, "instance2")
        self.assertFalse(new_instance_2.visible_to_students)
        self.assertEqual(self._as_id(new_instance_2.teachers.all()), teacher_names)
        self.assertEqual(new_instance_2.assistants.count(), 0)

    def _as_id(self, items):
        return [a.id for a in items]

    def _as_names(self, items):
        return [a.name for a in items]

    def _as_class(self, items):
        return [a.__class__ for a in items]

    @override_settings(SIS_PLUGIN_MODULE = 'course.sis_test')
    @override_settings(SIS_PLUGIN_CLASS = 'SisTest')
    def test_clone_from_sis(self):
        instance = CourseInstance.objects.get(id=1)

        url = instance.get_url('course-clone')
        self.client.login(username='testTeacher', password='testPassword')

        # Full clone
        response = self.client.post(url, {
            'url': 'sis-test',
            'instance_name': 'sis-instance',
            'teachers': True,
            'assistants': True,
            'menuitems': True,
            'usertags': True,
            'key_year': 2022,
            'key_month': 'Test',
            'sis': '123',
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        stripped_content = response.content.decode("utf-8").replace("modal-submit-error alert alert-danger", "")
        self.assertNotIn("alert alert-danger", stripped_content)
        self.assertIn("alert alert-success", stripped_content)

        # The asserted values are coming from in sis_test.py
        sis_instance = CourseInstance.objects.get(course=instance.course, url="sis-test")
        self.assertFalse(sis_instance.visible_to_students)
        self.assertEqual(
            list(a.user.username for a in sis_instance.teachers.all()),
            [ "testTeacher", "teacher-A" ]
        )
        self.assertEqual(
            sis_instance.starting_time,
            datetime.fromisoformat("2022-05-31 21:00:00+00:00")
        )
        self.assertEqual(
            sis_instance.ending_time,
            datetime.fromisoformat("2022-08-19 21:00:00+00:00")
        )

    @override_settings(SIS_PLUGIN_MODULE = 'course.sis_test')
    @override_settings(SIS_PLUGIN_CLASS = 'SisTest')
    def test_clone_when_sis_course_is_not_found(self):
        instance = CourseInstance.objects.get(id=1)
        response = Response()
        response.status_code = 404
        error = HTTPError(response=response)

        self.client.login(username='testTeacher', password='testPassword')
        with patch('course.sis_test.SisTest.get_instances', side_effect=error):
            with self.assertNoLogs('aplus.course', level='ERROR'):
                response = self.client.get(instance.get_url('course-clone'))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="sis"')

        response = Response()
        response.status_code = 500
        error = HTTPError(response=response)
        with patch('course.sis_test.SisTest.get_instances', side_effect=error):
            with self.assertLogs('aplus.course', level='ERROR'):
                response = self.client.get(instance.get_url('course-clone'))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="sis"')

class BatchAssessTest(CourseTestCase):

    @classmethod
    def setUpTestData(cls):
        cls.setUpCourse()

    def test_batch_assess(self):

        instance = CourseInstance.objects.get(id=1)
        exercise = BaseExercise.objects.get(id=1)
        url = instance.get_url('batch-assess') # pylint: disable=unused-variable

        json_to_post = dumps({
          'objects': [
            {
              'students_by_student_id': [self.student.userprofile.student_id],
              'feedback': 'Generic exercise feedback',
              'grader': self.teacher.userprofile.id,
              'exercise_id': 1,
              'submission_time': '2014-09-24 11:50',
              'points': 99
            }
          ]
        })

        self.client.login(username='testTeacher', password='testPassword')

        response = self.client.post('/course/instance/teachers/batch-assess/',
            {'submissions_json': json_to_post}, follow=True)

        self.assertContains(response, 'New submissions stored.')
        subs = exercise.get_submissions_for_student(self.student.userprofile, exclude_errors=True)
        self.assertEqual(len(subs), 1)
        sub = subs.first()
        self.assertEqual(sub.feedback, 'Generic exercise feedback')
        self.assertEqual(sub.grade, 99)

    def test_batch_assessment_uses_each_submission_time_for_the_bonus(self):
        cutoff = self.now + timedelta(hours=4)
        self.module.early_submission_bonus_in_use = True
        self.module.early_submission_bonus = 0.4
        self.module.early_submission_deadline = cutoff
        self.module.closing_time = cutoff + timedelta(hours=8)
        self.module.early_bonus_decay_steps = 4
        self.module.late_submissions_allowed = True
        self.module.late_submission_deadline = cutoff + timedelta(hours=12)
        self.module.late_submission_penalty = 0.25
        self.module.save()

        self.client.force_login(self.teacher)
        grades_by_time = {
            self.now: 112,
            cutoff + timedelta(hours=2): 96,
            cutoff + timedelta(hours=9): 80,
        }
        payload = dumps({'objects': [
            {
                'students_by_user_id': [self.student.pk],
                'exercise_id': self.exercise.pk,
                'submission_time': submitted_at.isoformat(),
                'points': 80,
                'feedback': 'Batch feedback',
            }
            for submitted_at in grades_by_time
        ]})
        response = self.client.post(
            self.instance.get_url('batch-assess'), {'submissions_json': payload}, HTTP_ACCEPT='application/json',
        )

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {'success': True})
        submissions = self.exercise.get_submissions_for_student(self.student.userprofile)
        self.assertEqual(submissions.count(), len(grades_by_time))
        for submission in submissions:
            with self.subTest(submitted_at=submission.submission_time):
                self.assertEqual(submission.grade, grades_by_time[submission.submission_time])
                self.assertEqual(submission.completion_points, 80)
                self.assertEqual(submission.status, Submission.STATUS.READY)
                # Staff-created submissions do not incur a late penalty.
                self.assertIsNone(submission.late_penalty_applied)
