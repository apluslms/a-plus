from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from django.contrib.auth.models import User
from django.conf import settings
from django.urls import reverse
from django.test import TestCase, override_settings
from django.test.client import Client
from django.utils import timezone
from django.utils.html import json_script
from django.utils.translation import gettext
from rest_framework.authtoken.models import Token

from course.models import Course, CourseInstance, CourseHook, CourseModule, \
    LearningObjectCategory, StudentGroup
from exercise.models import BaseExercise, Submission
from exercise.exercise_models import CourseChapter, LTI1p3Exercise, LearningObject
from exercise.protocol.exercise_page import ExercisePage
from external_services.lti1p3 import LTI1p3AuthValidator
from external_services.models import LTI1p3Service
from lib.language import get_content_language
from lib.localization_syntax import format_localization
from news.forms import NewsForm
from news.models import News

class CourseTestCase(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.client = Client()

        cls.user = User(username="testUser")
        cls.user.set_password("testPassword")
        cls.user.save()

        cls.grader = User(username="grader", is_staff=True)
        cls.grader.set_password("graderPassword")
        cls.grader.save()

        cls.superuser = User(username="staff", is_staff=True, is_superuser=True)
        cls.superuser.set_password("staffPassword")
        cls.superuser.save()

        cls.user1 = User(username="testUser1")
        cls.user1.set_password("testPassword")
        cls.user1.save()
        cls.user1.userprofile.student_id = '333333'
        cls.user1.userprofile.organization = settings.LOCAL_ORGANIZATION
        cls.user1.userprofile.save()

        cls.user2 = User(username="testUser2")
        cls.user2.set_password("testPassword")
        cls.user2.save()
        cls.user2.userprofile.student_id = '555555'
        cls.user2.userprofile.organization = settings.LOCAL_ORGANIZATION
        cls.user2.userprofile.save()

        cls.course = Course.objects.create(
            name="test course",
            code="123456",
            url="Course-Url"
        )

        cls.today = timezone.now()
        cls.tomorrow = cls.today + timedelta(days=1)
        cls.two_days_from_now = cls.tomorrow + timedelta(days=1)
        cls.yesterday = cls.today - timedelta(days=1)

        cls.past_course_instance = CourseInstance.objects.create(
            instance_name="Fall 2011 day 0",
            starting_time=cls.yesterday,
            ending_time=cls.today,
            course=cls.course,
            url="T-00.1000_d0",
            sis_id=456
        )

        cls.current_course_instance = CourseInstance.objects.create(
            instance_name="Fall 2011 day 1",
            starting_time=cls.today,
            ending_time=cls.tomorrow,
            course=cls.course,
            url="T-00.1000_d1",
            sis_id=123
        )

        cls.future_course_instance = CourseInstance.objects.create(
            instance_name="Fall 2011 day 2",
            starting_time=cls.tomorrow,
            ending_time=cls.two_days_from_now,
            course=cls.course,
            url="T-00.1000_d2"
        )

        cls.hidden_course_instance = CourseInstance.objects.create(
            instance_name="Secret super course",
            starting_time=cls.tomorrow,
            ending_time=cls.two_days_from_now,
            course=cls.course,
            url="T-00.1000_hidden",
            visible_to_students=False
        )

        cls.course_module = CourseModule.objects.create(
            name="test module",
            url="test-module",
            points_to_pass=10,
            course_instance=cls.current_course_instance,
            opening_time=cls.today,
            closing_time=cls.tomorrow
        )

        cls.course_module_with_reading_open = CourseModule.objects.create(
            name="test module",
            url="test-module-reading-open",
            points_to_pass=10,
            course_instance=cls.current_course_instance,
            opening_time=cls.today,
            closing_time=cls.tomorrow,
            reading_opening_time=cls.yesterday
        )

        cls.course_module_with_late_submissions_allowed = CourseModule.objects.create(
            name="test module",
            url="test-module-late",
            points_to_pass=50,
            course_instance=cls.current_course_instance,
            opening_time=cls.today,
            closing_time=cls.tomorrow,
            late_submissions_allowed=True,
            late_submission_deadline=cls.two_days_from_now,
            late_submission_penalty=0.2
        )

        cls.learning_object_category = LearningObjectCategory.objects.create(
            name="test category",
            course_instance=cls.current_course_instance,
            points_to_pass=5
        )

        #cls.hidden_learning_object_category = LearningObjectCategory.objects.create(
        #    name="hidden category",
        #    course_instance=cls.current_course_instance
        #)
        #cls.hidden_learning_object_category.hidden_to.add(cls.user.userprofile)

        cls.learning_object = LearningObject.objects.create(
            name="test learning object",
            course_module=cls.course_module,
            category=cls.learning_object_category,
            url='l1',
        )

        cls.broken_learning_object = LearningObject.objects.create(
            name="test learning object",
            course_module=cls.course_module_with_late_submissions_allowed,
            category=cls.learning_object_category,
            url='l2',
        )

        cls.base_exercise = BaseExercise.objects.create(
            name="test exercise",
            course_module=cls.course_module,
            category=cls.learning_object_category,
            service_url="http://localhost/",
            url='b1',
        )

        cls.submission = Submission.objects.create(
            exercise=cls.base_exercise,
            grader=cls.grader.userprofile
        )
        cls.submission.submitters.add(cls.user.userprofile)

        cls.course_hook = CourseHook.objects.create(
            hook_url="test_hook_url",
            course_instance=cls.current_course_instance
        )


class CourseLanguageTest(CourseTestCase):

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.instance = cls.current_course_instance
        cls.instance.language = '|en|fi|'
        cls.instance.view_content_to = CourseInstance.VIEW_ACCESS.PUBLIC
        cls.instance.save(update_fields=['language', 'view_content_to'])
        cls.course_url = cls.instance.get_absolute_url()
        cls.language_url = cls.instance.get_url('set-enrollment-language')
        cls.user.userprofile.language = 'en'
        cls.user.userprofile.save(update_fields=['language'])

    def test_homepage_shows_course_language_hint_without_language_options(self):
        response = self.client.get('/', HTTP_ACCEPT_LANGUAGE='en')

        self.assertContains(response, 'id="course-language-heading"')
        self.assertContains(response, gettext('SELECT_COURSE_TO_CHANGE_LANGUAGE'))
        self.assertNotContains(response, 'aria-labelledby="course-language-heading"')

    def test_language_notice_only_appears_for_multilingual_courses(self):
        self.instance.index_mode = CourseInstance.INDEX_TYPE.TOC
        self.instance.save(update_fields=['index_mode'])
        notice_id = 'id="course-language-notice"'

        response = self.client.get(self.course_url)
        self.assertContains(response, f'<template {notice_id} data-course-instance="{self.instance.pk}">')
        self.assertNotContains(self.client.get('/'), notice_id)

        for language in ('fi', ''):
            with self.subTest(language=language):
                self.instance.language = language
                self.instance.save(update_fields=['language'])
                self.assertNotContains(self.client.get(self.course_url), notice_id)

    def test_course_without_configured_languages_shows_interface_fallback(self):
        self.instance.language = ''
        self.instance.save(update_fields=['language'])

        response = self.client.get(self.course_url, HTTP_ACCEPT_LANGUAGE='en')

        self.assertContains(response, gettext('COURSE_LANGUAGE_FOLLOWS_INTERFACE'))
        self.assertNotContains(response, gettext('SELECT_COURSE_TO_CHANGE_LANGUAGE'))
        self.assertNotContains(response, 'aria-labelledby="course-language-heading"')

    def test_single_language_course_keeps_interface_language_and_ignores_unavailable_preview(self):
        self.instance.language = 'fi'
        self.instance.save(update_fields=['language'])
        self.client.force_login(self.user)

        response = self.client.get(self.course_url, {'hl': 'en'})

        self.assertContains(response, '<html lang="en">')
        self.assertContains(response, 'id="course-language-heading"')
        self.assertEqual(response.context['course_language'], 'fi')
        self.assertNotContains(response, f'action="{self.language_url}"')
        self.assertIsNone(response.context['query_language'])

    def test_enrollment_choice_and_interface_choice_are_independent(self):
        self.instance.language = '|en|de|'
        self.instance.save(update_fields=['language'])
        self.instance.enroll_student(self.user)
        self.client.force_login(self.user)

        response = self.client.post(self.language_url, {'language': 'de', 'next': self.course_url}, follow=True)
        self.assertContains(response, '<html lang="en">')
        self.assertEqual(response.context['course_language'], 'de')
        self.assertEqual(self.instance.get_enrollment_for(self.user).language, 'de')

        response = self.client.post(reverse('set-user-language'), {
            'language': 'fi', 'next': self.course_url,
        }, follow=True)
        self.assertContains(response, '<html lang="fi">')
        self.assertEqual(response.context['course_language'], 'de')

        response = self.client.post(self.language_url, {'language': '', 'next': self.course_url}, follow=True)
        self.assertContains(response, '<html lang="fi">')
        self.assertEqual(response.context['course_language'], 'en')
        self.assertEqual(self.instance.get_enrollment_for(self.user).language, '')

    def test_course_choice_without_enrollment_is_scoped_to_the_course(self):
        self.client.force_login(self.user)
        self.past_course_instance.language = '|en|fi|'
        self.past_course_instance.view_content_to = CourseInstance.VIEW_ACCESS.PUBLIC
        self.past_course_instance.save(update_fields=['language', 'view_content_to'])

        self.client.post(self.language_url, {'language': 'fi', 'next': self.course_url})
        self.assertEqual(self.client.get(self.course_url).context['course_language'], 'fi')
        other = self.client.get(self.past_course_instance.get_absolute_url())
        self.assertEqual(other.status_code, 200)
        self.assertEqual(other.context['course_language'], 'en')
        self.user.userprofile.refresh_from_db()
        self.assertEqual(self.user.userprofile.language, 'en')

    def test_anonymous_interface_cookie_does_not_replace_course_choice(self):
        self.client.post(self.language_url, {'language': 'fi', 'next': self.course_url})
        self.assertNotIn(settings.LANGUAGE_COOKIE_NAME, self.client.cookies)
        self.client.post(reverse('set-user-language'), {'language': 'en', 'next': '/'})

        self.assertEqual(self.client.get('/').headers['Content-Language'], 'en')
        response = self.client.get(self.course_url)
        self.assertContains(response, '<html lang="en">')
        self.assertEqual(response.context['course_language'], 'fi')

    def test_guest_course_choice_survives_enrollment(self):
        self.instance.enrollment_audience = CourseInstance.ENROLLMENT_AUDIENCE.ALL_USERS
        self.instance.save(update_fields=['enrollment_audience'])
        self.client.force_login(self.user)
        self.client.post(self.language_url, {'language': 'fi', 'next': self.course_url})

        response = self.client.post(self.instance.get_url('enroll'), follow=True)

        self.assertContains(response, '<html lang="en">')
        self.assertEqual(response.context['course_language'], 'fi')
        self.assertEqual(self.instance.get_enrollment_for(self.user).language, 'fi')

        other_browser = Client()
        other_browser.force_login(self.user)
        other_browser.post(self.language_url, {'language': '', 'next': self.course_url})

        response = self.client.get(self.course_url)
        self.assertIsNone(response.context['course_language_preference'])
        self.assertEqual(response.context['course_language'], 'en')

    def test_saved_course_choice_survives_api_enrollment(self):
        self.instance.enrollment_audience = CourseInstance.ENROLLMENT_AUDIENCE.ALL_USERS
        self.instance.save(update_fields=['enrollment_audience'])
        self.base_exercise.status = LearningObject.STATUS.ENROLLMENT
        self.base_exercise.save(update_fields=['status'])
        self.client.force_login(self.user)
        self.client.post(self.language_url, {'language': 'fi'})

        def grade(exercise, submission, _request):
            submission.status = Submission.STATUS.READY
            submission.save(update_fields=['status'])
            return ExercisePage(exercise)

        with patch.object(BaseExercise, 'grade', autospec=True, side_effect=grade):
            response = self.client.post(f'/api/v2/exercises/{self.base_exercise.pk}/submissions/submit/?hl=en')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.instance.get_enrollment_for(self.user).language, 'fi')

    def test_saved_course_choice_survives_lti_enrollment(self):
        self.client.post(self.language_url, {'language': 'fi'})
        launch_data = {
            'https://purl.imsglobal.org/spec/lti/claim/ext': {'user_username': self.user.username},
            'https://purl.imsglobal.org/spec/lti/claim/custom': self.instance.get_url_kwargs(),
            'https://purl.imsglobal.org/spec/lti/claim/roles': [
                'http://purl.imsglobal.org/vocab/lis/v2/membership#Learner',
            ],
        }

        with (patch('lti_tool.views.get_tool_conf'),
              patch('lti_tool.views.get_launch_data_storage'),
              patch('lti_tool.views.DjangoMessageLaunch') as launch):
            launch.return_value.get_launch_data.return_value = launch_data
            launch.return_value.get_launch_id.return_value = 'test-launch'
            launch.return_value.is_resource_launch.return_value = True
            response = self.client.post(f'{reverse("lti-launch")}?hl=en')

        self.assertRedirects(response, self.instance.get_url('lti-course'), fetch_redirect_response=False)
        self.assertEqual(self.instance.get_enrollment_for(self.user).language, 'fi')

    def test_shared_course_preview_does_not_save_either_language(self):
        self.client.force_login(self.user)
        response = self.client.get(self.course_url, {'hl': 'fi'})

        self.assertEqual(response.headers['Content-Language'], 'en')
        self.assertEqual(response.context['course_language'], 'fi')
        self.assertEqual(response.context['query_language'], 'fi')
        self.assertContains(response, f'data-course-language-scope="{self.course_url}"')
        self.assertEqual(self.client.get(self.course_url).context['course_language'], 'en')
        self.assertNotContains(self.client.get('/'), 'data-course-language-scope')

    def test_language_switch_redirects_to_relative_path_with_query_and_fragment(self):
        next_url = f'{self.course_url}?tab=material&hl=fi#question'
        response = self.client.post(self.language_url, {'language': 'fi', 'next': next_url})
        self.assertRedirects(response, f'{self.course_url}?tab=material#question', fetch_redirect_response=False)

        response = self.client.post(reverse('set-user-language'), {
            'language': 'en', 'next': next_url, 'keep_course_preview': '1',
        })
        self.assertRedirects(response, next_url, fetch_redirect_response=False)

    def test_language_switch_rejects_absolute_targets_and_ignores_referer(self):
        for endpoint in (self.language_url, reverse('set-user-language')):
            for next_url in ('', f'http://testserver{self.course_url}', 'https://example.com/'):
                with self.subTest(endpoint=endpoint, next_url=next_url):
                    response = self.client.post(endpoint, {'language': 'fi', 'next': next_url},
                                                HTTP_REFERER=f'http://testserver{self.course_url}')
                    self.assertRedirects(response, '/', fetch_redirect_response=False)

    def test_ajax_language_switch_without_return_path_has_no_content(self):
        response = self.client.post(self.language_url, {'language': 'fi'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code, 204)

    def test_exercise_includes_reminder_titles_for_both_course_languages(self):
        self.client.force_login(self.user)
        self.instance.language = '|en-us|fi|'
        self.instance.save(update_fields=['language'])
        titles = {'fi': 'Luku 1', 'en': 'Reading & practice'}
        self.base_exercise.name = format_localization(titles)
        self.base_exercise.save(update_fields=['name'])

        with patch('exercise.exercise_models.load_exercise_page', return_value=ExercisePage(self.base_exercise)):
            response = self.client.get(self.base_exercise.get_absolute_url(), {'hl': 'fi'})

        numbered_titles = {'en-us': '1.1 Reading & practice', 'fi': '1.1 Luku 1'}
        self.assertContains(response, json_script(numbered_titles, 'left-off-reminder-titles'), html=True)

    def test_results_index_includes_localized_reading_reminder_titles(self):
        self.client.force_login(self.user)
        self.instance.index_mode = CourseInstance.INDEX_TYPE.RESULTS
        self.instance.save(update_fields=['index_mode'])
        titles = {'en': 'Reading & practice', 'fi': 'Kurssin esittely'}
        chapter = CourseChapter.objects.create(
            course_module=self.course_module,
            category=self.learning_object_category,
            url='reading',
            name=format_localization(titles),
            service_url='https://grader.example/reading',
        )

        for language, title in titles.items():
            with self.subTest(language=language):
                response = self.client.get(self.course_url, {'hl': language})
                self.assertEqual(response.context['course_language'], language)
                soup = BeautifulSoup(response.content, 'html.parser')
                entry = soup.find('template', attrs={'data-reminder-url': chapter.get_absolute_url()})
                self.assertIsNotNone(entry)
                self.assertTrue(entry['data-reminder-title'].endswith(title))

    def test_questionnaire_fetch_and_grade_use_the_form_language(self):
        self.instance.enroll_student(self.user)
        self.client.force_login(self.user)
        self.base_exercise.service_url = format_localization({
            'en': 'https://grader.example/questionnaire/en',
            'fi': 'https://grader.example/questionnaire/fi',
        })
        self.base_exercise.save(update_fields=['service_url'])
        page = ExercisePage(self.base_exercise)
        page.content = '<form><input type="hidden" name="__grader_lang" value="fi"></form>'

        with patch('exercise.exercise_models.load_exercise_page', return_value=page) as load:
            response = self.client.get(self.base_exercise.get_url('exercise-plain'), {'hl': 'fi'})

        self.assertContains(response, '<html lang="en">')
        self.assertContains(response, f'<div lang="fi">{page.content}</div>', html=True)
        load_url = urlsplit(load.call_args.args[1])
        self.assertEqual(load_url.path, '/questionnaire/fi')
        self.assertEqual(parse_qs(load_url.query)['lang'], ['fi'])

        with patch('exercise.exercise_models.load_feedback_page', return_value=page) as grade:
            response = self.client.post(self.base_exercise.get_absolute_url(), {'__grader_lang': 'fi'})

        self.assertEqual(response.status_code, 302)
        grade_url = urlsplit(grade.call_args.args[1])
        self.assertEqual(grade_url.path, '/questionnaire/fi')
        self.assertEqual(parse_qs(grade_url.query)['lang'], ['fi'])
        submission = grade.call_args.args[3]
        submission.refresh_from_db()
        self.assertEqual(submission.lang, 'fi')

        original_language = get_content_language()
        with patch('exercise.exercise_models.load_exercise_page', return_value=page) as load:
            saved_page = submission.load(response.wsgi_request, allow_submit=False)

        self.assertEqual(saved_page.content_language, 'fi')
        self.assertEqual(urlsplit(load.call_args.args[1]).path, '/questionnaire/fi')
        self.assertEqual(get_content_language(), original_language)

    def test_invalid_course_choice_is_rejected(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(self.language_url, {'language': 'sv'}).status_code, 400)
        self.assertEqual(self.client.get(self.course_url).context['course_language'], 'en')

    def test_swedish_is_available_for_course_content_but_not_the_default_interface(self):
        self.instance.language = '|en|sv|'
        self.assertTrue(self.instance.is_valid_language('sv'))
        self.instance.save(update_fields=['language'])
        self.instance.enroll_student(self.user)
        self.client.force_login(self.user)

        self.assertNotContains(self.client.get('/'), 'name="language" value="sv"')
        preview = self.client.get(self.course_url, {'hl': 'sv'})
        self.assertContains(preview, '<html lang="en">')
        self.assertContains(preview, 'name="language" value="sv"')
        self.assertEqual(preview.context['course_language'], 'sv')
        response = self.client.post(self.language_url, {'language': 'sv', 'next': self.course_url}, follow=True)
        self.assertEqual(response.context['course_language'], 'sv')
        self.assertEqual(self.instance.get_enrollment_for(self.user).language, 'sv')

    def test_token_api_uses_profile_language_and_course_only_previews(self):
        self.instance.language = '|en|fi|sv|'
        self.instance.save(update_fields=['language'])
        self.instance.enroll_student(self.user)
        self.user.userprofile.language = 'fi'
        self.user.userprofile.save(update_fields=['language'])
        token, _created = Token.objects.get_or_create(user=self.user)
        endpoints = [
            f'/api/v2/courses/{self.instance.pk}/',
            f'/api/v2/exercises/{self.base_exercise.pk}/',
            f'/api/v2/submissions/{self.submission.pk}/',
        ]

        for endpoint in endpoints:
            for query, expected in [({}, 'fi'), ({'hl': 'sv'}, 'sv'), ({'hl': 'invalid'}, 'fi')]:
                with self.subTest(endpoint=endpoint, query=query):
                    response = self.client.get(
                        endpoint, query, HTTP_AUTHORIZATION=f'Token {token.key}', HTTP_ACCEPT_LANGUAGE='en',
                    )

                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.renderer_context['view'].course_language, expected)

    @override_settings(LANGUAGES=[('en', 'English'), ('zh-hans', 'Simplified Chinese')])
    def test_long_locale_codes_can_be_saved_for_interface_and_content(self):
        self.instance.language = '|en|zh-hans|'
        self.instance.save(update_fields=['language'])
        self.instance.enroll_student(self.user)
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('set-user-language'),
            {'language': 'zh-hans', 'next': self.course_url},
            follow=True,
        )
        self.assertEqual(response.headers['Content-Language'], 'zh-hans')
        response = self.client.post(self.language_url, {'language': 'zh-hans', 'next': self.course_url}, follow=True)
        self.assertEqual(response.context['course_language'], 'zh-hans')
        self.assertEqual(self.instance.get_enrollment_for(self.user).language, 'zh-hans')
        self.user.userprofile.refresh_from_db()
        self.assertEqual(self.user.userprofile.language, 'zh-hans')

    def test_course_menu_keeps_region_specific_option_values(self):
        self.instance.language = '|en-us|fi|'
        self.instance.save(update_fields=['language'])

        response = self.client.get(self.course_url, {'hl': 'en-us'})

        self.assertEqual(response.context['course_language'], 'en-us')
        self.assertContains(response, 'name="language" value="en-us"')

    def test_follow_interface_uses_offered_regional_locale(self):
        self.instance.language = '|fi|en-us|'
        self.instance.save(update_fields=['language'])

        response = self.client.get(self.course_url)

        self.assertContains(response, '<html lang="en">')
        self.assertEqual(response.context['course_language'], 'en-us')

    def test_front_page_titles_use_interface_language(self):
        self.course.name = format_localization({'en': 'English course title', 'fi': 'Finnish course title'})
        self.course.save(update_fields=['name'])
        self.instance.instance_name = format_localization({'en': 'English run name', 'fi': 'Finnish run name'})
        self.instance.save(update_fields=['instance_name'])

        response = self.client.get('/', {'hl': 'fi'})

        self.assertContains(response, 'Finnish course title')
        self.assertContains(response, 'Finnish run name')
        self.assertNotContains(response, 'English run name')

    @override_settings(LANGUAGES=[('en', 'English'), ('pt-br', 'Brazilian Portuguese')])
    def test_front_page_titles_fall_back_to_base_language(self):
        self.course.name = format_localization({'fi': 'Finnish course title', 'pt': 'Portuguese course title'})
        self.course.save(update_fields=['name'])

        response = self.client.get('/', {'hl': 'pt-br'})

        self.assertContains(response, '<html lang="pt-br">')
        self.assertContains(response, 'Portuguese course title')
        self.assertNotContains(response, 'Finnish course title')

    def test_module_introduction_and_news_follow_course_language(self):
        self.client.force_login(self.user)
        self.course_module.introduction = format_localization(
            {'en': '<p>English intro</p>', 'fi': '<p>Finnish intro</p>'}
        )
        self.course_module.save(update_fields=['introduction'])
        for language, title in [
            ('en', 'English announcement'),
            ('fi', 'Finnish announcement'),
            ('-', 'General announcement'),
        ]:
            News.objects.create(course_instance=self.instance, language=language, title=title)

        module = self.client.get(self.course_module.get_absolute_url(), {'hl': 'fi'})
        self.assertContains(module, '<p>Finnish intro</p>', html=True)
        self.assertNotContains(module, 'English intro')
        course = self.client.get(self.course_url, {'hl': 'fi'})
        self.assertContains(course, 'Finnish announcement')
        self.assertContains(course, 'General announcement')
        self.assertNotContains(course, 'English announcement')

    def test_news_editor_accepts_course_only_language(self):
        self.instance.language = '|en|de|'
        self.instance.save(update_fields=['language'])
        form = NewsForm({
            'audience': News.AUDIENCE.ALL_USERS,
            'publish': self.today,
            'language': 'de',
            'title': 'German announcement',
            'body': 'German announcement body',
        }, instance=News(course_instance=self.instance))

        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.assertContains(self.client.get(self.course_url, {'hl': 'de'}), 'German announcement')
        self.assertNotContains(self.client.get(self.course_url, {'hl': 'en'}), 'German announcement')

    def test_news_editor_labels_codes_without_exact_metadata(self):
        self.instance.language = '|FI|qaa|'
        form = NewsForm(instance=News(course_instance=self.instance))

        choices = dict(form.fields['language'].choices)
        self.assertEqual(choices['FI'], 'suomi')
        self.assertEqual(choices['qaa'], 'qaa')

    @override_settings(
        SESSION_COOKIE_SAMESITE='None', SESSION_COOKIE_SECURE=True,
        CSRF_COOKIE_SAMESITE='None', CSRF_COOKIE_SECURE=True,
    )
    def test_embedded_lti_course_has_a_language_menu_and_can_switch(self):
        self.instance.enroll_student(self.user)
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.user)
        url = self.instance.get_url('lti-course')
        language_url = self.instance.get_url('lti-set-enrollment-language')
        interface_url = reverse('set-user-language')
        launch = {'https://purl.imsglobal.org/spec/lti/claim/custom': self.instance.get_url_kwargs()}

        with patch('lti_tool.views.parse_lti_session_params', return_value=(object(), launch)):
            response = browser.get(url, secure=True)
            self.assertContains(response, f'action="{language_url}"')
            self.assertContains(response, f'action="{interface_url}"')
            self.assertNotIn('X-Frame-Options', response.headers)

            csrf_cookie = response.cookies[settings.CSRF_COOKIE_NAME]
            self.assertEqual(csrf_cookie['samesite'], 'None')
            self.assertTrue(csrf_cookie['secure'])
            form = {'language': 'fi', 'next': url}
            request_options = {'secure': True, 'HTTP_ORIGIN': 'https://testserver'}
            self.assertEqual(browser.post(language_url, form, **request_options).status_code, 403)

            forms = BeautifulSoup(response.content, 'html.parser')
            token = forms.select_one(f'form[action="{language_url}"] input[name="csrfmiddlewaretoken"]')
            response = browser.post(language_url, {**form, 'csrfmiddlewaretoken': token['value']},
                                    follow=True, **request_options)
            self.assertContains(response, '<html lang="en">')
            self.assertEqual(response.context['course_language'], 'fi')

            forms = BeautifulSoup(response.content, 'html.parser')
            token = forms.select_one(f'form[action="{interface_url}"] input[name="csrfmiddlewaretoken"]')
            response = browser.post(interface_url, {**form, 'csrfmiddlewaretoken': token['value']},
                                    follow=True, **request_options)
            self.assertContains(response, '<html lang="fi">')
            self.assertEqual(response.context['course_language'], 'fi')

    def test_embedded_lti_preview_exposes_both_course_scopes(self):
        self.instance.enroll_student(self.user)
        self.client.force_login(self.user)
        lti_url = self.instance.get_url('lti-course')
        launch = {'https://purl.imsglobal.org/spec/lti/claim/custom': self.instance.get_url_kwargs()}

        with patch('lti_tool.views.parse_lti_session_params', return_value=(object(), launch)):
            response = self.client.get(lti_url, {'hl': 'fi'})

        self.assertContains(response, f'data-course-language-scope="{self.course_url}"')
        self.assertContains(response, f'data-lti-course-language-scope="{lti_url}"')
        self.assertEqual(response.context['course_language'], 'fi')

    def test_lti_launch_uses_course_session_language_and_preview(self):
        service = LTI1p3Service.objects.create(
            url='https://tool.example/launch', login_url='https://tool.example/login',
            client_id='tool-client', deployment_id='tool-deployment',
        )
        exercise = LTI1p3Exercise.objects.create(
            course_module=self.course_module, category=self.learning_object_category,
            url='lti-exercise', name='LTI exercise', lti_service=service,
        )
        self.client.force_login(self.user)
        self.client.post(self.language_url, {'language': 'fi', 'next': self.course_url})

        for query, language in (({}, 'fi'), ({'hl': 'en'}, 'en'), ({}, 'fi')):
            with self.subTest(language=language, query=query):
                response = self.client.get(exercise.get_absolute_url(), query)
                self.assertEqual(response.status_code, 200)
                hint = BeautifulSoup(response.content, 'html.parser').find('input', {'name': 'lti_message_hint'})
                self.assertIsNotNone(hint)
                validator = LTI1p3AuthValidator(self.user, {'client_id': service.client_id}, hint['value'])
                token = {}
                validator._set_launch_presentation(token)
                self.assertEqual(
                    token['https://purl.imsglobal.org/spec/lti/claim/launch_presentation']['locale'],
                    language,
                )

    def test_embedded_lti_cannot_save_a_choice_for_another_course(self):
        self.instance.enroll_student(self.user)
        self.client.force_login(self.user)
        launch = {'https://purl.imsglobal.org/spec/lti/claim/custom': self.past_course_instance.get_url_kwargs()}

        with patch('lti_tool.views.parse_lti_session_params', return_value=(object(), launch)):
            response = self.client.post(self.instance.get_url('lti-set-enrollment-language'), {'language': 'fi'})

        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.instance.get_enrollment_for(self.user).language, '')


class CourseTest(CourseTestCase):

    def test_course_instance_open(self):
        self.assertFalse(self.past_course_instance.is_open())
        self.assertTrue(self.current_course_instance.is_open())
        self.assertFalse(self.future_course_instance.is_open())

    def test_course_url(self):
        self.assertEqual("/Course-Url/T-00.1000_d1/", self.current_course_instance.get_absolute_url())
        self.assertEqual("/Course-Url/T-00.1000_hidden/", self.hidden_course_instance.get_absolute_url())

    def test_course_staff(self):
        self.assertFalse(self.current_course_instance.is_assistant(self.user))
        self.assertFalse(self.current_course_instance.is_teacher(self.user))
        self.assertFalse(self.current_course_instance.is_course_staff(self.user))
        self.assertEqual(0, len(self.current_course_instance.get_course_staff_profiles()))

        self.current_course_instance.add_assistant(self.user.userprofile)

        self.assertTrue(self.current_course_instance.is_assistant(self.user))
        self.assertFalse(self.current_course_instance.is_teacher(self.user))
        self.assertTrue(self.current_course_instance.is_course_staff(self.user))
        self.assertEqual(1, len(self.current_course_instance.get_course_staff_profiles()))

        self.current_course_instance.add_teacher(self.user.userprofile)

        self.assertFalse(self.current_course_instance.is_assistant(self.user))
        self.assertTrue(self.current_course_instance.is_teacher(self.user))
        self.assertTrue(self.current_course_instance.is_course_staff(self.user))
        self.assertEqual(1, len(self.current_course_instance.get_course_staff_profiles()))
        self.assertEqual("testUser", self.current_course_instance.get_course_staff_profiles()[0].shortname)

        self.current_course_instance.clear_assistants()

        self.assertFalse(self.current_course_instance.is_assistant(self.user))
        self.assertTrue(self.current_course_instance.is_teacher(self.user))
        self.assertTrue(self.current_course_instance.is_course_staff(self.user))
        self.assertEqual(1, len(self.current_course_instance.get_course_staff_profiles()))

        self.current_course_instance.clear_teachers()

        self.assertFalse(self.current_course_instance.is_assistant(self.user))
        self.assertFalse(self.current_course_instance.is_teacher(self.user))
        self.assertFalse(self.current_course_instance.is_course_staff(self.user))
        self.assertEqual(0, len(self.current_course_instance.get_course_staff_profiles()))

    def test_course_instance_submitters(self):
        students = self.current_course_instance.get_submitted_profiles()
        self.assertEqual(1, len(students))
        self.assertEqual("testUser", students[0].shortname)

        submission2 = Submission.objects.create(
            exercise=self.base_exercise,
            grader=self.grader.userprofile)
        submission2.submitters.add(self.user.userprofile)

        students = self.current_course_instance.get_submitted_profiles()
        self.assertEqual(1, len(students))
        self.assertEqual("testUser", students[0].shortname)

        submission3 = Submission.objects.create(
            exercise=self.base_exercise,
            grader=self.user.userprofile)
        submission3.submitters.add(self.grader.userprofile)

        students = self.current_course_instance.get_submitted_profiles()
        self.assertEqual(2, len(students))
        self.assertEqual("testUser", students[0].shortname)
        self.assertEqual("grader", students[1].shortname)

    def test_course_instance_visibility(self):
        self.assertTrue(self.current_course_instance.is_visible_to())
        self.assertFalse(self.hidden_course_instance.is_visible_to())
        self.assertTrue(self.current_course_instance.is_visible_to(self.user))
        self.assertFalse(self.hidden_course_instance.is_visible_to(self.user))
        self.assertTrue(self.current_course_instance.is_visible_to(self.superuser))
        self.assertTrue(self.hidden_course_instance.is_visible_to(self.superuser))

    def test_course_instance_get_visible(self):
        open_course_instances = CourseInstance.objects.get_visible()
        self.assertEqual(3, len(open_course_instances))
        self.assertTrue(self.current_course_instance in open_course_instances)
        self.assertTrue(self.future_course_instance in open_course_instances)

        open_course_instances = CourseInstance.objects.get_visible(self.user)
        self.assertEqual(3, len(open_course_instances))
        self.assertTrue(self.current_course_instance in open_course_instances)
        self.assertTrue(self.future_course_instance in open_course_instances)

        open_course_instances = CourseInstance.objects.get_visible(self.superuser)
        self.assertEqual(4, len(open_course_instances))
        self.assertTrue(self.current_course_instance in open_course_instances)
        self.assertTrue(self.future_course_instance in open_course_instances)
        self.assertTrue(self.hidden_course_instance in open_course_instances)

    def test_course_instance_unicode_string(self):
        self.assertEqual("123456 test course: Fall 2011 day 1", str(self.current_course_instance))
        self.assertEqual("123456 test course: Secret super course", str(self.hidden_course_instance))

    def test_course_hook_unicode_string(self):
        self.assertEqual("123456 test course: Fall 2011 day 1 -> test_hook_url", str(self.course_hook))

    def test_course_module_late_submission_point_worth(self):
        self.assertEqual(0, self.course_module.get_late_submission_point_worth())
        self.assertEqual(80, self.course_module_with_late_submissions_allowed.get_late_submission_point_worth())

    def test_course_module_open(self):
        self.assertFalse(self.course_module.is_open(self.yesterday))
        self.assertTrue(self.course_module.is_open(self.today))
        self.assertTrue(self.course_module.is_open())
        self.assertTrue(self.course_module.is_open(self.tomorrow))
        self.assertFalse(self.course_module.is_open(self.two_days_from_now))

    def test_course_module_open_with_reading_opening_time(self):
        self.assertTrue(self.course_module_with_reading_open.is_open(self.yesterday))
        self.assertTrue(self.course_module_with_reading_open.is_open(self.today))
        self.assertTrue(self.course_module_with_reading_open.is_open())
        self.assertTrue(self.course_module_with_reading_open.is_open(self.tomorrow))
        self.assertFalse(self.course_module_with_reading_open.is_open(self.two_days_from_now))

    def test_course_module_exercises_open(self):
        self.assertFalse(self.course_module.have_exercises_been_opened(self.yesterday))
        self.assertTrue(self.course_module.have_exercises_been_opened(self.today))
        self.assertTrue(self.course_module.have_exercises_been_opened())
        self.assertTrue(self.course_module.have_exercises_been_opened(self.tomorrow))
        self.assertTrue(self.course_module.have_exercises_been_opened(self.two_days_from_now))
        self.assertTrue(self.course_module.reading_opening_time is None)

    def test_course_module_exercises_open_with_reading_opening_time(self):
        self.assertFalse(self.course_module_with_reading_open.have_exercises_been_opened(self.yesterday))
        self.assertTrue(self.course_module_with_reading_open.have_exercises_been_opened(self.today))
        self.assertTrue(self.course_module_with_reading_open.have_exercises_been_opened())
        self.assertTrue(self.course_module_with_reading_open.have_exercises_been_opened(self.tomorrow))
        self.assertTrue(self.course_module_with_reading_open.have_exercises_been_opened(self.two_days_from_now))
        self.assertTrue(
            self.course_module_with_reading_open.opening_time
            > self.course_module_with_reading_open.reading_opening_time
        )

    def test_course_module_after_open(self):
        self.assertFalse(self.course_module.is_after_open(self.yesterday))
        self.assertTrue(self.course_module.is_after_open(self.today))
        self.assertTrue(self.course_module.is_after_open())
        self.assertTrue(self.course_module.is_after_open(self.tomorrow))
        self.assertTrue(self.course_module.is_after_open(self.two_days_from_now))

    def test_course_views(self):
        response = self.client.get('/no_course/test', follow=True)
        self.assertEqual(response.status_code, 404)
        response = self.client.get(self.current_course_instance.get_absolute_url(), follow=True)
        self.assertTrue(response.redirect_chain)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'userprofile/login.html')

        self.client.login(username="testUser", password="testPassword")
        response = self.client.get('/no_course/test', follow=True)
        self.assertEqual(response.status_code, 404)
        response = self.client.get(self.current_course_instance.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 200)

        self.assertEqual(response.context["course"], self.course)
        self.assertEqual(response.context["instance"], self.current_course_instance)
        self.assertFalse(response.context["is_assistant"])
        self.assertFalse(response.context["is_teacher"])

        response = self.client.get(self.hidden_course_instance.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 403)

    def test_course_teacher_views(self):
        url = self.current_course_instance.get_edit_url()
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)

        self.client.login(username="testUser", password="testPassword")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 403)

        self.current_course_instance.add_assistant(self.grader.userprofile)
        self.client.login(username="grader", password="graderPassword")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 403)
        response = self.client.get(self.current_course_instance.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["is_assistant"])
        self.assertFalse(response.context["is_teacher"])

        self.current_course_instance.clear_assistants()
        self.current_course_instance.add_teacher(self.grader.userprofile)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        response = self.client.get(self.current_course_instance.get_absolute_url(), follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["is_assistant"])
        self.assertTrue(response.context["is_teacher"])

        self.client.logout()
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)

        self.client.login(username="staff", password="staffPassword")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["is_assistant"])
        self.assertTrue(response.context["is_teacher"])

    def test_all_submissions_status_filter_includes_invalidated(self) -> None:
        invalidated_submission = Submission.objects.create(
            exercise=self.base_exercise,
            grader=self.grader.userprofile,
            status=Submission.STATUS.READY,
        )
        invalidated_submission.submitters.add(self.user.userprofile)
        invalidated_submission.set_invalidated()
        invalidated_submission.save()

        self.client.login(username="staff", password="staffPassword")
        response = self.client.get(
            self.current_course_instance.get_url('all-submissions'),
            {'status': 'invalidated'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<option value="invalidated" selected>')
        self.assertEqual(
            [row['submission'].id for row in response.context['submission_data']],
            [invalidated_submission.id],
        )

    def test_groups(self):
        group = StudentGroup(course_instance=self.current_course_instance)
        group.save()
        group.members.add(self.user.userprofile,self.grader.userprofile)
        self.assertEqual(StudentGroup.get_exact(self.current_course_instance,
            [self.user.userprofile,self.grader.userprofile]), group)
        self.assertEqual(StudentGroup.get_exact(self.current_course_instance,
            [self.user.userprofile,self.superuser.userprofile]), None)

    def test_student_enroll(self):
        self.assertFalse(self.current_course_instance.is_student(self.user1))
        self.assertFalse(self.current_course_instance.is_student(self.user2))
        self.client.login(username="staff", password="staffPassword")
        response = self.client.post( # pylint: disable=unused-variable
            reverse("enroll-students", kwargs={
                'course_slug': self.course.url,
                'instance_slug': self.current_course_instance.url,
            }),
            {'user_profiles': f'{self.user1.id},{self.user2.id}'}
        )
        self.assertTrue(self.current_course_instance.is_student(self.user1))
        self.assertTrue(self.current_course_instance.is_student(self.user2))

    @override_settings(SIS_PLUGIN_MODULE = 'course.sis_test')
    @override_settings(SIS_PLUGIN_CLASS = 'SisTest')
    def test_student_enroll_from_sis(self):
        self.assertFalse(self.current_course_instance.is_student(self.user1))
        self.assertFalse(self.current_course_instance.is_student(self.user2))
        self.client.login(username="staff", password="staffPassword")
        response = self.client.post( # pylint: disable=unused-variable
            reverse("enroll-students", kwargs={
                'course_slug': self.course.url,
                'instance_slug': self.current_course_instance.url,
            }),
            {'user_profiles': [ ], 'sis': '123'}
        )
        self.assertTrue(self.current_course_instance.is_student(self.user1))
        self.assertTrue(self.current_course_instance.is_student(self.user2))

        # Sisu import should not remove manually enrolled students
        self.past_course_instance.enroll_student(self.user1)
        self.assertTrue(self.past_course_instance.is_student(self.user1))
        response = self.client.post(
            reverse("enroll-students", kwargs={
                'course_slug': self.course.url,
                'instance_slug': self.past_course_instance.url,
            }),
            {'user_profiles': [ ], 'sis': '456'}
        )
        self.assertTrue(self.past_course_instance.is_student(self.user1))

        # Test unenroll
        self.past_course_instance.enroll_student(self.user1, from_sis=True)
        self.past_course_instance.enroll_student(self.user2, from_sis=True)
        self.assertTrue(self.past_course_instance.is_student(self.user1))
        self.assertTrue(self.past_course_instance.is_student(self.user2))
        response = self.client.post(
            reverse("enroll-students", kwargs={
                'course_slug': self.course.url,
                'instance_slug': self.past_course_instance.url,
            }),
            {'user_profiles': [ ], 'sis': '456'}
        )
        self.assertFalse(self.past_course_instance.is_student(self.user1))
        self.assertFalse(self.past_course_instance.is_student(self.user2))

    def test_last_instance_view_hidden_module(self):
        course = Course.objects.create(
            name="Last instance view course",
            code="111111",
            url="last_instance_view",
        )

        older_instance = CourseInstance.objects.create(
            instance_name="older instance",
            starting_time=self.today,
            ending_time=self.tomorrow,
            course=course,
            url="expected",
        )
        # Add a ready module to the older course instance.
        older_module = CourseModule.objects.create( # pylint: disable=unused-variable
            name="older module",
            url="older-module",
            points_to_pass=10,
            course_instance=older_instance,
            opening_time=self.today,
            closing_time=self.tomorrow,
            status=CourseModule.STATUS.READY,
        )

        newer_instance = CourseInstance.objects.create(
            instance_name="newer instance",
            starting_time=self.yesterday,
            ending_time=self.tomorrow,
            course=course,
            url="invalid",
        )
        # Add a hidden module to the newer course instance.
        newer_module = CourseModule.objects.create( # pylint: disable=unused-variable
            name="newer module",
            url="newer-module",
            points_to_pass=10,
            course_instance=newer_instance,
            opening_time=self.yesterday,
            closing_time=self.tomorrow,
            status=CourseModule.STATUS.HIDDEN,
        )


        response = self.client.get('/last_instance_view/', follow=True)
        self.assertEqual(response.status_code, 200)

        # The redirect should point to the older instance with a visible module.
        self.assertEqual(response.context['next'] , '/last_instance_view/expected/')

    def test_last_instance_view_not_yet_open_module(self):
        self.current_course_instance.enroll_student(self.user1)
        self.client.login(username='testUser1', password='testPassword')
        response = self.client.get('/Course-Url/', follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.redirect_chain), 1)
        self.assertEqual(response.redirect_chain[0][0], '/Course-Url/T-00.1000_d1/')

    def test_last_instance_view_open_modules(self):
        course = Course.objects.create(
            name="Last instance view course",
            code="CS-111111",
            url="cs-111111",
        )

        # Two years ago.
        instance1 = CourseInstance.objects.create(
            instance_name="Instance 1",
            starting_time=self.today - timedelta(weeks=105),
            ending_time=self.today - timedelta(weeks=91),
            course=course,
            url="instance1",
        )
        module1 = CourseModule.objects.create( # pylint: disable=unused-variable
            name="Module 1",
            url="module1",
            points_to_pass=10,
            course_instance=instance1,
            opening_time=self.today - timedelta(weeks=104),
            closing_time=self.today - timedelta(weeks=102),
            status=CourseModule.STATUS.READY,
        )

        # One year ago.
        instance2 = CourseInstance.objects.create(
            instance_name="Instance 2",
            starting_time=self.today - timedelta(weeks=53),
            ending_time=self.today - timedelta(weeks=39),
            course=course,
            url="instance2",
        )
        module2 = CourseModule.objects.create( # pylint: disable=unused-variable
            name="Module 2",
            url="module2",
            points_to_pass=10,
            course_instance=instance2,
            opening_time=self.today - timedelta(weeks=52),
            closing_time=self.today - timedelta(weeks=50),
            status=CourseModule.STATUS.READY,
        )

        # This course instance has just recently started.
        instance3 = CourseInstance.objects.create(
            instance_name="Instance 3",
            starting_time=self.today - timedelta(weeks=1),
            ending_time=self.today + timedelta(weeks=14),
            course=course,
            url="instance3",
        )
        module3 = CourseModule.objects.create( # pylint: disable=unused-variable
            name="Module 3",
            url="module3",
            points_to_pass=10,
            course_instance=instance3,
            opening_time=self.today - timedelta(days=6),
            closing_time=self.today + timedelta(weeks=1),
            status=CourseModule.STATUS.READY,
        )

        instance1.enroll_student(self.user1)
        instance2.enroll_student(self.user1)
        instance3.enroll_student(self.user1)
        self.client.login(username='testUser1', password='testPassword')
        response = self.client.get('/cs-111111/', follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.redirect_chain), 1)
        self.assertEqual(response.redirect_chain[0][0], '/cs-111111/instance3/')

    def test_last_instance_view_almost_concurrent_instances(self):
        course = Course.objects.create(
            name="Last instance view course",
            code="CS-111111",
            url="cs-111111",
        )

        # One year ago.
        instance1 = CourseInstance.objects.create(
            instance_name="Instance 1",
            starting_time=self.today - timedelta(weeks=54),
            ending_time=self.today - timedelta(weeks=47),
            course=course,
            url="instance1",
        )
        module1 = CourseModule.objects.create( # pylint: disable=unused-variable
            name="Module 1",
            url="module1",
            points_to_pass=10,
            course_instance=instance1,
            opening_time=self.today - timedelta(weeks=54),
            closing_time=self.today - timedelta(weeks=51),
            status=CourseModule.STATUS.READY,
        )

        # Two course instances this year.
        instance2 = CourseInstance.objects.create(
            instance_name="Instance 2",
            starting_time=self.today - timedelta(weeks=3),
            ending_time=self.today + timedelta(weeks=4),
            course=course,
            url="instance2",
        )
        module2 = CourseModule.objects.create( # pylint: disable=unused-variable
            name="Module 2",
            url="module2",
            points_to_pass=10,
            course_instance=instance2,
            opening_time=self.today - timedelta(weeks=2),
            closing_time=self.today - timedelta(days=1),
            status=CourseModule.STATUS.READY,
        )
        module2b = CourseModule.objects.create( # pylint: disable=unused-variable
            name="Module 2b",
            url="module2b",
            points_to_pass=20,
            course_instance=instance2,
            opening_time=self.today + timedelta(days=1),
            closing_time=self.today + timedelta(weeks=1),
            status=CourseModule.STATUS.READY,
        )

        instance3 = CourseInstance.objects.create(
            instance_name="Instance 3",
            starting_time=self.today - timedelta(weeks=10),
            ending_time=self.today,
            course=course,
            url="instance3",
        )
        module3 = CourseModule.objects.create( # pylint: disable=unused-variable
            name="Module 3",
            url="module3",
            points_to_pass=10,
            course_instance=instance3,
            opening_time=self.today - timedelta(weeks=10),
            closing_time=self.today - timedelta(weeks=1),
            status=CourseModule.STATUS.READY,
        )

        instance1.enroll_student(self.user1)
        instance2.enroll_student(self.user1)
        instance3.enroll_student(self.user1)
        self.client.login(username='testUser1', password='testPassword')
        response = self.client.get('/cs-111111/', follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.redirect_chain), 1)
        self.assertEqual(response.redirect_chain[0][0], '/cs-111111/instance2/')

    def test_last_instance_view_only_future_instances(self):
        course = Course.objects.create(
            name="Last instance view course",
            code="CS-111111",
            url="cs-111111",
        )

        # Starting in a month.
        instance1 = CourseInstance.objects.create(
            instance_name="Instance 1",
            starting_time=self.today + timedelta(weeks=4),
            ending_time=self.today + timedelta(weeks=19),
            course=course,
            url="instance1",
        )
        module1 = CourseModule.objects.create( # pylint: disable=unused-variable
            name="Module 1",
            url="module1",
            points_to_pass=10,
            course_instance=instance1,
            opening_time=self.today + timedelta(weeks=4),
            closing_time=self.today + timedelta(weeks=18),
            status=CourseModule.STATUS.READY,
        )

        # Starts in a year.
        instance2 = CourseInstance.objects.create(
            instance_name="Instance 2",
            starting_time=self.today + timedelta(weeks=53),
            ending_time=self.today + timedelta(weeks=60),
            course=course,
            url="instance2",
        )
        module2 = CourseModule.objects.create( # pylint: disable=unused-variable
            name="Module 2",
            url="module2",
            points_to_pass=10,
            course_instance=instance2,
            opening_time=self.today + timedelta(weeks=53),
            closing_time=self.today + timedelta(weeks=56),
            status=CourseModule.STATUS.UNLISTED,
        )
        module2b = CourseModule.objects.create( # pylint: disable=unused-variable
            name="Module 2b",
            url="module2b",
            points_to_pass=20,
            course_instance=instance2,
            opening_time=self.today + timedelta(weeks=56),
            closing_time=self.today + timedelta(weeks=59),
            status=CourseModule.STATUS.HIDDEN,
        )

        # Starts after instance2.
        instance3 = CourseInstance.objects.create(
            instance_name="Instance 3",
            starting_time=self.today + timedelta(weeks=61),
            ending_time=self.today + timedelta(weeks=70),
            course=course,
            url="instance3",
        )
        module3 = CourseModule.objects.create( # pylint: disable=unused-variable
            name="Module 3",
            url="module3",
            points_to_pass=10,
            course_instance=instance3,
            opening_time=self.today + timedelta(weeks=61),
            closing_time=self.today + timedelta(weeks=70),
            status=CourseModule.STATUS.HIDDEN,
        )

        instance1.enroll_student(self.user1)
        instance2.enroll_student(self.user1)
        instance3.enroll_student(self.user1)
        self.client.login(username='testUser1', password='testPassword')
        response = self.client.get('/cs-111111/', follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.redirect_chain), 1)
        # This is not ideal, but this is how it currently works.
        # All instances start in the future, thus the latest instance is
        # the one that has the very latest starting time even though
        # there are earlier course instances that would start sooner.
        # It could make sense if the redirect targeted the next course instance
        # that is about to start soon.
        self.assertEqual(response.redirect_chain[0][0], '/cs-111111/instance3/')

        # Make the future course instances hidden from students except
        # the one that starts soon.
        instance2.visible_to_students = False
        instance2.save()
        instance3.visible_to_students = False
        instance3.save()

        response = self.client.get('/cs-111111/', follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.redirect_chain), 1)
        self.assertEqual(response.redirect_chain[0][0], '/cs-111111/instance1/')

    def test_last_instance_view_after_instance_ending(self):
        course = Course.objects.create(
            name="Last instance view course",
            code="CS-111111",
            url="cs-111111",
        )

        # One year ago.
        instance1 = CourseInstance.objects.create(
            instance_name="Instance 1",
            starting_time=self.today - timedelta(weeks=52),
            ending_time=self.today - timedelta(weeks=40),
            course=course,
            url="instance1",
        )
        module1 = CourseModule.objects.create( # pylint: disable=unused-variable
            name="Module 1",
            url="module1",
            points_to_pass=10,
            course_instance=instance1,
            opening_time=self.today - timedelta(weeks=51),
            closing_time=self.today - timedelta(weeks=41),
            status=CourseModule.STATUS.READY,
        )

        # Ended recently.
        instance2 = CourseInstance.objects.create(
            instance_name="Instance 2",
            starting_time=self.today - timedelta(weeks=15),
            ending_time=self.today - timedelta(weeks=1),
            course=course,
            url="instance2",
        )
        module2 = CourseModule.objects.create( # pylint: disable=unused-variable
            name="Module 2",
            url="module2",
            points_to_pass=10,
            course_instance=instance2,
            opening_time=self.today - timedelta(weeks=15),
            closing_time=self.today - timedelta(weeks=12),
            status=CourseModule.STATUS.READY,
        )
        module2b = CourseModule.objects.create( # pylint: disable=unused-variable
            name="Module 2b",
            url="module2b",
            points_to_pass=20,
            course_instance=instance2,
            opening_time=self.today - timedelta(weeks=12),
            closing_time=self.today - timedelta(weeks=1),
            status=CourseModule.STATUS.UNLISTED,
        )

        # Starts in 6 months.
        instance3 = CourseInstance.objects.create(
            instance_name="Instance 3",
            starting_time=self.today + timedelta(weeks=25),
            ending_time=self.today + timedelta(weeks=40),
            course=course,
            url="instance3",
        )
        module3 = CourseModule.objects.create( # pylint: disable=unused-variable
            name="Module 3",
            url="module3",
            points_to_pass=10,
            course_instance=instance3,
            opening_time=self.today + timedelta(weeks=25),
            closing_time=self.today + timedelta(weeks=30),
            status=CourseModule.STATUS.READY,
        )

        instance1.enroll_student(self.user1)
        instance2.enroll_student(self.user1)
        self.client.login(username='testUser1', password='testPassword')
        response = self.client.get('/cs-111111/', follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.redirect_chain), 1)
        self.assertEqual(response.redirect_chain[0][0], '/cs-111111/instance2/')

        # Hide instance2 from students.
        instance2.visible_to_students = False
        instance2.save()

        response = self.client.get('/cs-111111/', follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.redirect_chain), 1)
        self.assertEqual(response.redirect_chain[0][0], '/cs-111111/instance1/')

    def test_last_instance_view_all_instances_hidden(self):
        course = Course.objects.create(
            name="Last instance view course",
            code="CS-111111",
            url="cs-111111",
        )

        # One year ago.
        instance1 = CourseInstance.objects.create(
            visible_to_students=False,
            instance_name="Instance 1",
            starting_time=self.today - timedelta(weeks=52),
            ending_time=self.today - timedelta(weeks=40),
            course=course,
            url="instance1",
        )
        module1 = CourseModule.objects.create( # pylint: disable=unused-variable
            name="Module 1",
            url="module1",
            points_to_pass=10,
            course_instance=instance1,
            opening_time=self.today - timedelta(weeks=51),
            closing_time=self.today - timedelta(weeks=41),
            status=CourseModule.STATUS.READY,
        )

        # Ended recently.
        instance2 = CourseInstance.objects.create(
            visible_to_students=False,
            instance_name="Instance 2",
            starting_time=self.today - timedelta(weeks=15),
            ending_time=self.today - timedelta(weeks=1),
            course=course,
            url="instance2",
        )
        module2 = CourseModule.objects.create( # pylint: disable=unused-variable
            name="Module 2",
            url="module2",
            points_to_pass=10,
            course_instance=instance2,
            opening_time=self.today - timedelta(weeks=15),
            closing_time=self.today - timedelta(weeks=12),
            status=CourseModule.STATUS.READY,
        )
        module2b = CourseModule.objects.create( # pylint: disable=unused-variable
            name="Module 2b",
            url="module2b",
            points_to_pass=20,
            course_instance=instance2,
            opening_time=self.today - timedelta(weeks=12),
            closing_time=self.today - timedelta(weeks=1),
            status=CourseModule.STATUS.READY,
        )

        # Starts in 6 months.
        instance3 = CourseInstance.objects.create(
            visible_to_students=False,
            instance_name="Instance 3",
            starting_time=self.today + timedelta(weeks=25),
            ending_time=self.today + timedelta(weeks=40),
            course=course,
            url="instance3",
        )
        module3 = CourseModule.objects.create( # pylint: disable=unused-variable
            name="Module 3",
            url="module3",
            points_to_pass=10,
            course_instance=instance3,
            opening_time=self.today + timedelta(weeks=25),
            closing_time=self.today + timedelta(weeks=30),
            status=CourseModule.STATUS.READY,
        )

        instance1.enroll_student(self.user1)
        instance2.enroll_student(self.user1)
        self.client.login(username='testUser1', password='testPassword')
        response = self.client.get('/cs-111111/', follow=True)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(len(response.redirect_chain), 0)

        # Show all course instances from students.
        instance1.visible_to_students = True
        instance1.save()
        instance2.visible_to_students = True
        instance2.save()
        instance3.visible_to_students = True
        instance3.save()

        response = self.client.get('/cs-111111/', follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.redirect_chain), 1)
        self.assertEqual(response.redirect_chain[0][0], '/cs-111111/instance2/')

        instance1.visible_to_students = False
        instance1.save()
        instance2.visible_to_students = False
        instance2.save()
        instance3.visible_to_students = False
        instance3.save()

        # Log in as a teacher.
        self.client.logout()
        instance1.add_teacher(self.user.userprofile)
        instance2.add_teacher(self.user.userprofile)
        instance3.add_teacher(self.user.userprofile)
        self.client.login(username='testUser', password='testPassword')

        response = self.client.get('/cs-111111/', follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.redirect_chain), 1)
        self.assertEqual(response.redirect_chain[0][0], '/cs-111111/instance3/')

        instance1.visible_to_students = True
        instance1.save()
        instance2.visible_to_students = True
        instance2.save()
        instance3.visible_to_students = True
        instance3.save()

        response = self.client.get('/cs-111111/', follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.redirect_chain), 1)
        self.assertEqual(response.redirect_chain[0][0], '/cs-111111/instance2/')

    def test_last_instance_view_no_instances(self):
        course = Course.objects.create(
            name="Last instance view course",
            code="CS-111111",
            url="cs-111111",
        )

        response = self.client.get('/cs-111111/', follow=True)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(len(response.redirect_chain), 0)

        self.client.login(username='testUser1', password='testPassword')
        response = self.client.get('/cs-111111/', follow=True)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(len(response.redirect_chain), 0)

        instance1 = CourseInstance.objects.create(
            visible_to_students=False,
            instance_name="Instance 1",
            starting_time=self.today - timedelta(weeks=15),
            ending_time=self.today + timedelta(weeks=1),
            course=course,
            url="instance1",
        )

        response = self.client.get('/cs-111111/', follow=True)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(len(response.redirect_chain), 0)

        # Show the course instance to students and the user should be redirected there.
        instance1.visible_to_students = True
        instance1.save()
        instance1.enroll_student(self.user1)

        response = self.client.get('/cs-111111/', follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.redirect_chain), 1)
        self.assertEqual(response.redirect_chain[0][0], '/cs-111111/instance1/')

    def test_last_instance_view_new_instance_has_closed_module(self):
        course = Course.objects.create(
            name="Last instance view course",
            code="CS-111111",
            url="cs-111111",
        )

        # One year ago.
        instance1 = CourseInstance.objects.create(
            instance_name="Instance 1",
            starting_time=self.today - timedelta(weeks=52),
            ending_time=self.today - timedelta(weeks=40),
            course=course,
            url="instance1",
        )
        module1 = CourseModule.objects.create( # pylint: disable=unused-variable
            name="Module 1",
            url="module1",
            points_to_pass=10,
            course_instance=instance1,
            opening_time=self.today - timedelta(weeks=51),
            closing_time=self.today - timedelta(weeks=41),
            status=CourseModule.STATUS.READY,
        )

        # Course instance has opened, but the modules have not yet opened.
        instance2 = CourseInstance.objects.create(
            instance_name="Instance 2",
            starting_time=self.today - timedelta(days=3),
            ending_time=self.today + timedelta(weeks=7),
            course=course,
            url="instance2",
        )
        module2 = CourseModule.objects.create(
            name="Module 2",
            url="module2",
            points_to_pass=10,
            course_instance=instance2,
            opening_time=self.today + timedelta(days=2),
            closing_time=self.today + timedelta(weeks=3),
            status=CourseModule.STATUS.READY,
        )
        module2b = CourseModule.objects.create( # pylint: disable=unused-variable
            name="Module 2b",
            url="module2b",
            points_to_pass=20,
            course_instance=instance2,
            opening_time=self.today + timedelta(weeks=2),
            closing_time=self.today + timedelta(weeks=6),
            status=CourseModule.STATUS.READY,
        )

        # Starts in 6 months.
        instance3 = CourseInstance.objects.create(
            instance_name="Instance 3",
            starting_time=self.today + timedelta(weeks=25),
            ending_time=self.today + timedelta(weeks=40),
            course=course,
            url="instance3",
        )
        module3 = CourseModule.objects.create( # pylint: disable=unused-variable
            name="Module 3",
            url="module3",
            points_to_pass=10,
            course_instance=instance3,
            opening_time=self.today + timedelta(weeks=25),
            closing_time=self.today + timedelta(weeks=30),
            status=CourseModule.STATUS.READY,
        )

        instance1.enroll_student(self.user1)
        instance2.enroll_student(self.user1)
        self.client.login(username='testUser1', password='testPassword')
        response = self.client.get('/cs-111111/', follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.redirect_chain), 1)
        self.assertEqual(response.redirect_chain[0][0], '/cs-111111/instance1/')

        # Move the module opening time in instance2 so that it has already opened.
        module2.opening_time = self.today - timedelta(days=1)
        module2.save()

        response = self.client.get('/cs-111111/', follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.redirect_chain), 1)
        self.assertEqual(response.redirect_chain[0][0], '/cs-111111/instance2/')
