from typing import Any, Dict, List, Optional, Union

from django import template
from django.conf import settings
from django.db import models
from django.utils.safestring import mark_safe

from course.models import CourseInstance, UserTagging
from exercise.cache.points import ExercisePoints
from lib.language import get_content_language
from lib.localization_syntax import pick_localized
from userprofile.models import UserProfile
from ..cache.menu import CachedTopMenu


register = template.Library()


def _prepare_topmenu(context):
    if 'topmenu' not in context:
        request = context.get('request', None)
        context['topmenu'] = CachedTopMenu(request.user if request else None)
    return context['topmenu']


def _deadline_extended_exercise_open(entry):
    personal_deadline = entry.personal_deadline
    return personal_deadline is not None


@register.inclusion_tag("course/_course_dropdown_menu.html", takes_context=True)
def course_menu(context):
    menu = _prepare_topmenu(context)
    return { "instances": menu.courses() }


@register.inclusion_tag('course/_group_select.html', takes_context=True)
def group_select(context):
    instance = context.get('instance', None)
    if not instance:
        return { 'groups': [] }
    menu = _prepare_topmenu(context)
    groups, selected = menu.groups(instance)
    return {
        'instance': instance,
        'groups': groups,
        'selected': selected,
    }


@register.filter
def parse_localization(entry):
    return pick_localized(entry, get_content_language())


@register.simple_tag(takes_context=True)
def localized_titles(context, entry):
    languages = context.get('course_languages') or (code for code, _ in settings.LANGUAGES)
    return {code: pick_localized(entry, code) for code in languages}


@register.filter
def list_languages(langs):
    listed = list(filter(lambda x: x, langs.split("|")))
    return listed


@register.filter
def is_visible_to(entry, user):
    return entry.is_visible_to(user)


@register.filter
def len_listed(entries):
    return len([e for e in entries if e.is_listed()])


@register.filter
def exercises_open(entry, now):
    return entry.opening_time <= now <= entry.closing_time


@register.filter
def deadline_extended_exercise_open(entry):
    return _deadline_extended_exercise_open(entry)


@register.filter
def deadline_extended_exercises_open(entry):
    return any(
        _deadline_extended_exercise_open(entry)
        for entry in entry.flatted
        if isinstance(entry, ExercisePoints)
    )


# List exercises in a module by deadline extension, to display in tooltip details
@register.filter
def deadline_extended_exercises_by_deadline(entry):
    deadlines_map = {}
    for e in entry.flatted:
        if isinstance(e, ExercisePoints) and e.personal_deadline is not None:
            if e.personal_deadline not in deadlines_map:
                deadlines_map[e.personal_deadline] = []
            deadlines_map[e.personal_deadline].append(e)
    return list(deadlines_map.items())


# Get the personal deadline if all exercises in a module have the same personal deadline
@register.filter
def deadline_extended_exercises_same_deadline(entry):
    deadlines = [
        e.personal_deadline
        for e in entry.flatted
        if isinstance(e, ExercisePoints)
    ]
    if not deadlines:
        return None
    if len(set(deadlines)) == 1:
        return deadlines[0]
    return None


@register.filter
def exercises_submittable(entry, now):
    if entry.late_allowed:
        return entry.opening_time <= now <= entry.late_time
    return entry.opening_time <= now <= entry.closing_time


@register.filter
def has_opened(entry, now):
    return entry.opening_time <= now


@register.filter
def url(model_object, name=None):
    if name:
        return model_object.get_url(name)
    return model_object.get_display_url()


@register.filter
def names(profiles):
    return ", ".join(p.user.get_full_name() for p in profiles)


@register.inclusion_tag("course/_profiles.html")
def profiles(
        profiles: Union[UserProfile, List[UserProfile], models.QuerySet[UserProfile]],
        instance: CourseInstance,
        is_teacher: bool
        ) -> Dict[str, Any]:
    if isinstance(profiles, UserProfile):
        profiles = [profiles]
    elif isinstance(profiles, models.QuerySet):
        # Avoid re-fetching the queryset
        profiles = list(profiles)
    return {
        'instance': instance,
        'profiles': profiles,
        'is_teacher': is_teacher,
    }


@register.simple_tag
def tags(profile, instance):
    tags = UserTagging.objects.get_all(profile, instance)
    return mark_safe(' '.join(tag.html_badge for tag in tags))


@register.simple_tag
def is_external_menu_url(url: Optional[str]) -> bool:
    if url and '://' in url:
        return True
    return False


@register.filter
def enrollment_audience(enrollment_audience_val):
    # convert enrollment audience Enum value to the string description
    return CourseInstance.ENROLLMENT_AUDIENCE[enrollment_audience_val]


@register.filter
def view_content_to(view_content_to_val):
    # convert "view content to" Enum value to the string description
    return CourseInstance.VIEW_ACCESS[view_content_to_val]


@register.filter
def is_banned_student(profile, course_instance):
    return course_instance.is_banned(profile.user)
