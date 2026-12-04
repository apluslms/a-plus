from django.utils import translation
from django.utils.cache import patch_vary_headers
from django.utils.deprecation import MiddlewareMixin
from django.shortcuts import render

from aplus.helpers_views import get_context
from lib.helpers import remove_query_param_from_url
from lib.language import supported_language


class LocaleMiddleware(MiddlewareMixin):

    def process_request(self, request):
        language = None
        if hasattr(request, 'user') and request.user.is_authenticated:
            language = supported_language(request.user.userprofile.language)
        if not language:
            language = translation.get_language_from_request(request)
        translation.activate(language)
        request.LANGUAGE_CODE = translation.get_language()

    def process_view(self, request, _view, _args, kwargs):
        query_language = request.GET.get('hl')
        if not query_language or ('course_slug' in kwargs and 'instance_slug' in kwargs):
            return None

        language = supported_language(query_language)
        if not language:
            context = get_context(request)
            context['url_without_language'] = remove_query_param_from_url(request.get_full_path(), 'hl')
            return render(request, '404.html', context, status=404)
        translation.activate(language)
        request.LANGUAGE_CODE = translation.get_language()
        return None

    def process_response(self, request, response):
        language = translation.get_language()
        patch_vary_headers(response, ('Accept-Language', 'Cookie'))
        if 'Content-Language' not in response:
            response['Content-Language'] = language
        return response
