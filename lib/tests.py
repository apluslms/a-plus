from typing import Optional
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.http import HttpResponse

from .remote_page import RemotePage
from .request_globals import RequestGlobal
from .widgets import EmailUserSelect


class TestGlobal(RequestGlobal):
    __test__ = False # Prevents this class from being picked up by pytest
    test = None
    def init(self):
        self.test = "test"


class PassthroughMiddleware:
    def __call__(self, _request):
        return


def capture_test_global(_get_response):
    def inner(_request):
        request_global_test_obj.obj = TestGlobal()
        return HttpResponse()
    return inner


request_global_test_obj = None
class RequestGlobalTest(SimpleTestCase):
    obj: Optional[TestGlobal]

    def setUp(self) -> None:
        global request_global_test_obj
        RequestGlobal.clear_globals()
        request_global_test_obj = self

    def test_clear_globals(self):
        obj = TestGlobal()
        RequestGlobal.clear_globals()
        obj2 = TestGlobal()
        self.assertIsNot(obj, obj2)

    def test_returns_same_object(self):
        obj = TestGlobal()
        self.assertIsInstance(obj, TestGlobal)
        obj2 = TestGlobal()
        self.assertIs(obj, obj2)
        obj3 = TestGlobal()
        self.assertIs(obj, obj3)

    def test_is_request_specific(self):
        with self.modify_settings(MIDDLEWARE={"append": ["lib.tests.capture_test_global"]}):
            obj2 = TestGlobal()
            self.client.get("/")
            self.assertIsInstance(self.obj, TestGlobal)
            obj2 = self.obj
            self.client.get("/")
            self.assertIsInstance(self.obj, TestGlobal)
            self.assertIsNot(self.obj, obj2)

    def test_is_cleared_at_the_end(self):
        with self.modify_settings(MIDDLEWARE={"append": ["lib.tests.capture_test_global"]}):
            self.client.get("/")
            obj2 = TestGlobal()
            self.assertIsInstance(self.obj, TestGlobal)
            self.assertIsInstance(obj2, TestGlobal)
            self.assertIsNot(self.obj, obj2)

    def test_init_called(self):
        obj = TestGlobal()
        self.assertEqual(obj.test, "test")


class RemotePageTest(SimpleTestCase):
    @patch('lib.remote_page.request_for_response')
    def test_chapter_links_strip_configured_locale_suffixes(self, request_for_response):
        request_for_response.return_value.text = (
            '<a data-aplus-chapter href="../module/subdir/chapter_zh-Hans.html#part">Chinese</a>'
            '<a data-aplus-chapter href="../module/chapter_en/#part">English</a>'
            '<a data-aplus-chapter href="../module/chapter_qa.html">Other</a>'
        )
        page = RemotePage('https://grader.example/chapter')

        page.fix_relative_urls(['en', 'zh-hans'])

        self.assertEqual([link['href'] for link in page.soup.find_all('a')], [
            '../../module/subdir_chapter/#part', '../../module/chapter/#part', '../../module/chapter_qa/',
        ])


class EmailUserSelectTest(TestCase):

    def setUp(self) -> None:
        self.user = User.objects.create_user(username='teacher', email='teacher@example.com')

    def test_label_refers_to_search_input(self):
        self.assertEqual(EmailUserSelect().id_for_label('id_teachers'), 'id_teachers_input')

    def test_bound_value_renders_selected_users(self):
        html = EmailUserSelect().render('teachers', str(self.user.id), attrs={'id': 'id_teachers'})
        self.assertIn(f'data-user-id="{self.user.id}"', html)
        self.assertIn('teacher@example.com', html)
