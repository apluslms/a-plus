from django.shortcuts import get_object_or_404, redirect
from django.utils.functional import cached_property
from django.utils.translation import get_language

from authorization.permissions import ACCESS
from exercise.cache.content import CachedContent
from exercise.cache.points import CachedPoints
from lib.helpers import remove_query_param_from_url
from lib.language import (
    ContentLanguage, choose_course_language, course_language_session_key, course_language_variant,
    get_user_interface_language,
)
from lib.viewbase import BaseTemplateView
from userprofile.viewbase import UserProfileMixin
from exercise.models import LearningObject
from .cache.students import CachedStudent
from .permissions import (
    CourseVisiblePermission,
    CourseModulePermission,
)
from .models import Course, CourseInstance, CourseModule, Enrollment


class CourseMixin(UserProfileMixin):
    course_kw = "course_slug"

    def get_resource_objects(self):
        super().get_resource_objects()
        self.course = get_object_or_404(
            Course,
            url=self._get_kwarg(self.course_kw)
        )
        self.note("course")


class CourseBaseView(CourseMixin, BaseTemplateView):
    pass


class CourseInstanceBaseMixin:
    course_kw = CourseMixin.course_kw
    instance_kw = "instance_slug"
    course_permission_classes = (
        CourseVisiblePermission,
    )
    context_properties = [
        "course", "content", "points", "user_course_data", "taggings"
    ]

    @cached_property
    def content_bare(self) -> CachedContent:
        """CachedContent for the instance but doesn't necessarily have the
        modules/exercises fetched"""
        if "content" in self.__dict__:
            return self.content

        return CachedContent(self.instance, prefetch_children=False)

    @cached_property
    def content(self) -> CachedContent:
        if "content_bare" in self.__dict__:
            self.content_bare.data.populate_children()
            return self.content_bare

        return CachedContent(self.instance)

    @cached_property
    def points(self) -> CachedPoints:
        return CachedPoints(self.instance, self.request.user, self.is_course_staff)

    @property
    def course(self) -> Course:
        return self.instance.course

    @cached_property
    def user_course_data(self):
        if self.instance and self.request.user.is_authenticated and not self.request.user.is_anonymous:
            return self.instance.get_enrollment_for(self.request.user)
        return None

    @cached_property
    def taggings(self):
        return CachedStudent(self.instance, self.request.user.id).data['tag_slugs']

    def get_permissions(self):
        perms = super().get_permissions()
        perms.extend((Perm() for Perm in self.course_permission_classes))
        return perms

    # get_course_instance_object

    def get_resource_objects(self):
        super().get_resource_objects()
        instance = self.get_course_instance_object()
        if instance is not None:
            self.instance = instance
            user = self.request.user
            self.is_student = self.instance.is_student(user)
            self.is_assistant = self.instance.is_assistant(user)
            self.is_teacher = self.instance.is_teacher(user)
            self.is_course_staff = self.is_teacher or self.is_assistant
            self.url_without_language = remove_query_param_from_url(self.request.get_full_path(), 'hl')
            self.url_without_limited = remove_query_param_from_url(self.request.get_full_path(), 'limited')
            self.pseudonymize = self.request.session.get('pseudonymize', False)
            self.select_course_language()
            self.note(
                "instance", "is_student", "is_assistant", "is_teacher", "is_course_staff",
                "url_without_language", "query_language", "pseudonymize", "course_language",
                "course_language_preference", "course_follow_language", "course_languages",
            )

    def select_course_language(self):
        self.course_languages = self.instance.languages
        enrollment = self.user_course_data
        self.course_language_preference = course_language_variant(
            self.course_languages,
            enrollment.language if enrollment is not None else
            self.request.session.get(course_language_session_key(self.instance.pk)),
        )
        interface_language = get_user_interface_language(self.request.user) or get_language()
        self.course_follow_language = choose_course_language(
            self.course_languages,
            interface_language,
            match_related=True,
        )
        self.query_language = course_language_variant(self.course_languages, self.request.GET.get('hl'))
        self.course_language = self.query_language or self.course_language_preference or self.course_follow_language
        ContentLanguage().code = self.course_language

    def get_access_mode(self):
        access_mode = super().get_access_mode()

        if hasattr(self, 'instance'):
            # Loosen the access mode if instance is public
            show_for = self.instance.view_content_to
            is_public = show_for == CourseInstance.VIEW_ACCESS.PUBLIC
            access_mode_student = access_mode in (ACCESS.STUDENT, ACCESS.ENROLL)
            if is_public and access_mode_student:
                access_mode = ACCESS.ANONYMOUS

        return access_mode

class CourseInstanceMixin(CourseInstanceBaseMixin, UserProfileMixin):
    def get_course_instance_object(self) -> CourseInstance:
        return get_object_or_404(
            CourseInstance.objects.prefetch_related('tabs'),
            url=self.kwargs[self.instance_kw],
            course__url=self.kwargs[self.course_kw],
        )

    def handle_no_permission(self):
        if (self.request.user.is_authenticated
                and not self.is_student
                and not self.is_course_staff
                and self.get_access_mode() in [ACCESS.STUDENT, ACCESS.ENROLLED]
                and self.instance.view_content_to == CourseInstance.VIEW_ACCESS.ENROLLED):
            # Redirect the user to the enrollment page instead of showing
            # a 403 Forbidden error, if:
            # - the user is signed in but not enrolled or staff
            # - the page is not a teacher page (e.g. edit course)
            # - the course is visible only to enrolled students
            #
            # If SIS enrollment is applied and course requires enrollment questionnaire,
            # redirect to the questionnaire instead.
            enrollment = self.user_course_data
            if enrollment and enrollment.status == Enrollment.ENROLLMENT_STATUS.PENDING:
                exercise = LearningObject.objects.find_enrollment_exercise(
                    self.instance, self.profile.is_external)
                if exercise:
                    return redirect(exercise.get_absolute_url())
            return redirect(self.instance.get_url('enroll'))
        return super().handle_no_permission()


class CourseInstanceBaseView(CourseInstanceMixin, BaseTemplateView):
    pass


class EnrollableViewMixin(CourseInstanceMixin):
    access_mode = ACCESS.ENROLL

    def enroll_student(self, *, use_pending=False):
        return self.instance.enroll_student(
            self.request.user, use_pending=use_pending, language=self.course_language_preference or '',
        )

    def get_common_objects(self):
        self.enrolled = self.is_student
        self.enrollable = (
            self.profile
            and self.instance.is_enrollable(self.profile.user)
        )
        self.note('enrolled', 'enrollable')


class CourseModuleBaseMixin:
    module_kw = "module_slug"
    module_permissions_classes = (
        CourseModulePermission,
    )

    def get_permissions(self):
        perms = super().get_permissions()
        perms.extend((Perm() for Perm in self.module_permissions_classes))
        return perms

    # get_course_module_object

    def get_resource_objects(self):
        super().get_resource_objects()
        self.module = self.get_course_module_object()
        self.note("module")


class CourseModuleMixin(CourseModuleBaseMixin, CourseInstanceMixin):
    def get_course_module_object(self):
        return get_object_or_404(
            CourseModule,
            url=self.kwargs[self.module_kw],
            course_instance=self.instance
        )


class CourseModuleBaseView(CourseModuleMixin, BaseTemplateView):
    pass
