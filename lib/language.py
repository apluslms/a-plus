from contextlib import contextmanager

from django.conf import settings
from django.http import HttpResponse, HttpResponseRedirect
from django.utils import translation
from django.utils.http import url_has_allowed_host_and_scheme

from .helpers import is_ajax, remove_query_param_from_url
from .request_globals import RequestGlobal


class ContentLanguage(RequestGlobal):
    ABSTRACT = False
    code = None


def get_content_language():
    return ContentLanguage().code or translation.get_language() or settings.LANGUAGE_CODE


@contextmanager
def override_content_language(code):
    state = ContentLanguage()
    previous = state.code
    state.code = code
    try:
        yield
    finally:
        state.code = previous


def supported_language(code):
    if isinstance(code, str) and code:
        try:
            return translation.get_supported_language_variant(code)
        except LookupError:
            pass
    return None


def get_user_interface_language(user):
    profile = getattr(user, 'userprofile', None) if user.is_authenticated else None
    return supported_language(getattr(profile, 'language', None))


def course_language_session_key(instance_id):
    return f'course-language:{instance_id}'


def course_language_variant(languages, code, *, match_related=False):
    if not isinstance(code, str) or not code:
        return None
    code = code.lower()
    base_code = code.partition('-')[0]
    variants = {language.lower(): language for language in languages}
    match = variants.get(code) or variants.get(base_code)
    if match or not match_related:
        return match
    return next((language for variant, language in variants.items() if variant.startswith(f'{base_code}-')), None)


def choose_course_language(languages, *preferences, match_related=False):
    for preference in preferences:
        language = (
            course_language_variant(languages, preference, match_related=match_related)
            if languages else supported_language(preference)
        )
        if language:
            return language
    return languages[0] if languages else settings.LANGUAGE_CODE


def language_redirect(request, *, keep_preview=False):
    next_url = request.POST.get('next', request.GET.get('next'))
    if not next_url and is_ajax(request):
        return HttpResponse(status=204)

    if not keep_preview and url_has_allowed_host_and_scheme(next_url, allowed_hosts=None):
        next_url = remove_query_param_from_url(next_url, 'hl')
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts=None):
        return HttpResponseRedirect(next_url)
    return HttpResponseRedirect('/')
