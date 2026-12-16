from collections import defaultdict
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Set, Tuple, Union

from django.db.models.aggregates import Count
from django.db.models.query import QuerySet
from rest_framework import viewsets
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework_csv.renderers import CSVRenderer
from rest_framework_extensions.mixins import NestedViewSetMixin

from lib.api.renderers import CSVExcelRenderer
from lib.api.core import APlusJSONRenderer
from lib.api.mixins import MeUserMixin
from lib.api.constants import REGEX_INT_ME
from course.api.mixins import CourseResourceMixin
from course.permissions import IsCourseAdminOrUserObjIsSelf
from exercise.exercise_models import BaseExercise
from exercise.submission_models import SubmissionQuerySet
from userprofile.models import UserProfile

from ...cache.points import CachedPoints, ExercisePoints
from ...models import Submission
from .submission_sheet import filter_best_submissions, submissions_sheet
from .aggregate_sheet import aggregate_sheet
from .aggregate_points import aggregate_points


MandatoryGroup = Tuple[int, Optional[int]]


class PointOptions(NamedTuple):
    """
    The submission statuses excluded from the results and the point inclusion options
    of the results table, parsed from the URL parameters of a request.
    """
    exclude_list: List[str] # Submission.STATUS
    show_unofficial: bool
    show_unconfirmed: bool


class MandatoryGroupPassers(NamedTuple):
    """
    The students who have passed each mandatory group of exercises, as fetched by
    `CourseResultsDataViewSet.get_mandatory_group_passers`.

    The submissions of an exercise are hidden from the results of a student who has not
    passed any exercise of its mandatory group. Instead of materializing the hidden
    exercises of every student, which needs memory proportional to the number of students
    times the number of exercises, this stores the students of every group and answers
    the question of a single submission with `is_hidden`.
    """
    group_of_exercise: Dict[int, MandatoryGroup]
    passed_by_group: Dict[MandatoryGroup, Set[int]]

    def is_hidden(self, user_id: int, exercise_id: int) -> bool:
        group = self.group_of_exercise.get(exercise_id)
        return group is not None and user_id not in self.passed_by_group.get(group, ())


class CourseSubmissionDataViewSet(NestedViewSetMixin,
                                  MeUserMixin,
                                  CourseResourceMixin,
                                  viewsets.ReadOnlyModelViewSet):
    """
    The `submissiondata` endpoint returns information in CSV format about the
    users' submissions in exercises in the course.

    Operations
    ----------

    `GET /courses/<course_id>/submissiondata/`:
        returns the submission data of all users as CSV.

    `GET /courses/<course_id>/submissiondata/<user_id>`:
        returns the submission data of a specific user as CSV.

    `GET /courses/<course_id>/submissiondata/me`:
        returns the submission data of the current user as CSV.

    All operations support the following URL parameters for filtering:

    - `filter`: the exercise number as a string, including module and chapter numbers
        (format N.N.N)
    - `category_id`: id of the exercise category
    - `module_id`: id of the course module
    - `exercise_id`: id of the exercise
    - `best`: "yes" or "no"; "no" includes all different submissions from same submitters
    - `field`: return submission data only for the given field, e.g., "field_0"
    """
    permission_classes = api_settings.DEFAULT_PERMISSION_CLASSES + [
        IsCourseAdminOrUserObjIsSelf,
    ]
    filter_backends = (
        IsCourseAdminOrUserObjIsSelf,
    )
    renderer_classes = [
        CSVRenderer,
        CSVExcelRenderer,
    ] + api_settings.DEFAULT_RENDERER_CLASSES
    lookup_field = 'user_id'
    lookup_url_kwarg = 'user_id'
    lookup_value_regex = REGEX_INT_ME
    parent_lookup_map = {'course_id': 'enrollment.course_instance.id'}

    def get_queryset(self):
        if self.action == 'list':
            return self.instance.students
        return self.instance.course_staff_and_students

    def get_search_args(self, request):
        return {
            'number': request.GET.get('filter'),
            'category_id': int_or_none(request.GET.get('category_id')),
            'module_id': int_or_none(request.GET.get('module_id')),
            'exercise_id': int_or_none(request.GET.get('exercise_id')),
            'filter_for_assistant': not self.is_teacher,
            'best': request.GET.get('best') != 'no',
        }

    def list( # pylint: disable=arguments-differ
            self,
            request: Request,
            version: Optional[Union[int, str]] = None, # pylint: disable=unused-argument
            course_id: Optional[Union[int, str]] = None, # pylint: disable=unused-argument
            ) -> Response:
        profiles = self.filter_queryset(self.get_queryset())
        search_args = self.get_search_args(request)
        # Here, CachedPoints is only used to find the exercises whose feedback
        # is visible to the request user, and not the points for that user.
        # Therefore it is okay to use CachedPoints, even though this view
        # includes many users and CachedPoints includes only one.
        points = CachedPoints(self.instance, request.user, self.is_course_staff)
        ids = [e.id for e in self.content.search_exercises(**search_args)]
        revealed_ids = get_revealed_exercise_ids(search_args, points)
        queryset = Submission.objects.filter(
            exercise_id__in=ids,
            submitters__in=profiles
        ).prefetch_related('exercise', 'notifications', 'files').distinct()
        return self.serialize_submissions(request, queryset, revealed_ids, best=search_args['best'])

    def retrieve( # pylint: disable=arguments-differ
            self,
            request: Request,
            version: Optional[Union[int, str]] = None, # pylint: disable=unused-argument
            course_id: Optional[Union[int, str]] = None, # pylint: disable=unused-argument
            user_id: Optional[Union[int, str]] = None, # pylint: disable=unused-argument
            ) -> Response:
        profile = self.get_object()
        search_args = self.get_search_args(request)
        points = CachedPoints(self.instance, profile.user, self.is_course_staff)
        ids = points.submission_ids(**search_args)
        revealed_ids = get_revealed_exercise_ids(search_args, points)
        queryset = Submission.objects.filter(
            id__in=ids
        ).prefetch_related('exercise', 'notifications', 'files')
        return self.serialize_submissions(request, queryset, revealed_ids)

    def serialize_submissions(
            self,
            request: Request,
            queryset: QuerySet[Submission],
            revealed_ids: Set[int],
            best: bool = False
            ) -> Response:
        submissions = list(queryset.order_by('exercise_id', 'id'))
        if best:
            submissions = filter_best_submissions(submissions, revealed_ids)

        # Pick out a single field.
        field = request.GET.get('field')
        if field:
            def submitted_field(submission, name):
                for key,val in (submission.submission_data or []):
                    if key == name:
                        return val
                return ""
            vals = [submitted_field(s, field) for s in submissions]
            return Response([v for v in vals if v != ""])
        data,fields = submissions_sheet(request, submissions, revealed_ids)
        self.renderer_fields = fields
        response = Response(data)
        if isinstance(getattr(request, 'accepted_renderer'), CSVRenderer):
            response['Content-Disposition'] = 'attachment; filename="submissions.csv"'
        elif isinstance(getattr(request, 'accepted_renderer'), APlusJSONRenderer):
            response['Content-Disposition'] = 'attachment; filename="submissions.json"'
        return response

    def get_renderer_context(self):
        context = super().get_renderer_context()
        context['header'] = getattr(self, 'renderer_fields', None)
        return context


class CoursePendingSubmissionDataViewSet(CourseSubmissionDataViewSet):
    """
    The `pendingsubmissiondata` endpoint returns information in CSV format about the
    users' submissions in exercises in the course. Similar to the 'submissiondata' endpoint,
    but overrides the serialize_submissions method to include submissions with any status,
    such as waiting for grading or error.
    """
    include_all_submissions = True
    def serialize_submissions(
            self,
            request: Request,
            queryset: QuerySet[Submission],
            revealed_ids: Set[int],
            best: bool = False
            ) -> Response:
        submissions = list(queryset.order_by('exercise_id', 'id'))
        if best:
            submissions = filter_best_submissions(submissions, revealed_ids, self.include_all_submissions)

        # Pick out a single field.
        field = request.GET.get('field')
        if field:
            def submitted_field(submission, name):
                for key,val in (submission.submission_data or []):
                    if key == name:
                        return val
                return ""
            vals = [submitted_field(s, field) for s in submissions]
            return Response([v for v in vals if v != ""])
        data,fields = submissions_sheet(request, submissions, revealed_ids)
        self.renderer_fields = fields
        response = Response(data)
        if isinstance(getattr(request, 'accepted_renderer'), CSVRenderer):
            response['Content-Disposition'] = 'attachment; filename="submissions.csv"'
        elif isinstance(getattr(request, 'accepted_renderer'), APlusJSONRenderer):
            response['Content-Disposition'] = 'attachment; filename="submissions.json"'
        return response


class CourseAggregateDataViewSet(NestedViewSetMixin,
                                 MeUserMixin,
                                 CourseResourceMixin,
                                 viewsets.ReadOnlyModelViewSet):
    """
    The `aggregatedata` endpoint returns aggregate information in CSV format
    about the users' submissions in exercises in the course.

    Operations
    ----------

    `GET /courses/<course_id>/aggregatedata/`:
        returns the aggregate submission data of all users as CSV.

    `GET /courses/<course_id>/aggregatedata/<user_id>`:
        returns the aggregate submission data of a specific user as CSV.

    `GET /courses/<course_id>/aggregatedata/me`:
        returns the aggregate submission data of the current user as CSV.

    All operations support the following URL parameters for filtering:

    - `filter`: the exercise number as a string, including module and chapter numbers
        (format N.N.N)
    - `category_id`: id of the exercise category
    - `module_id`: id of the course module
    - `exercise_id`: id of the exercise
    """
    # submission_count, total_points, max_points, (time_usage) / exercise / chapter / module
    permission_classes = api_settings.DEFAULT_PERMISSION_CLASSES + [
        IsCourseAdminOrUserObjIsSelf,
    ]
    filter_backends = (
        IsCourseAdminOrUserObjIsSelf,
    )
    renderer_classes = [
        CSVRenderer,
    ] + api_settings.DEFAULT_RENDERER_CLASSES
    lookup_field = 'user_id'
    lookup_url_kwarg = 'user_id'
    lookup_value_regex = REGEX_INT_ME
    parent_lookup_map = {'course_id': 'enrollment.course_instance.id'}

    def get_queryset(self):
        if self.action == 'list':
            return self.instance.students
        return self.instance.course_staff_and_students

    def get_search_args(self, request):
        return {
            'number': request.GET.get('filter'),
            'category_id': int_or_none(request.GET.get('category_id')),
            'module_id': int_or_none(request.GET.get('module_id')),
            'exercise_id': int_or_none(request.GET.get('exercise_id')),
            'filter_for_assistant': not self.is_teacher,
        }
    # pylint: disable-next=arguments-differ unused-argument
    def list(self, request, version=None, course_id=None):
        profiles = self.filter_queryset(self.get_queryset())
        return self.serialize_profiles(request, profiles)
    # pylint: disable-next=arguments-differ unused-argument
    def retrieve(self, request, version=None, course_id=None, user_id=None):
        return self.serialize_profiles(request, [self.get_object()])

    def serialize_profiles(self, request: Request, profiles: QuerySet[UserProfile]) -> Response:
        search_args = self.get_search_args(request)
        entry, exercises = self.content.search_entries(**search_args)
        ids = [e.id for e in exercises if e.type == 'exercise']
        points = CachedPoints(self.instance, request.user, self.is_course_staff)
        revealed_ids = get_revealed_exercise_ids(search_args, points)
        aggr = (
            Submission.objects
            .filter(exercise__in=ids, submitters__in=profiles)
            .exclude(status__in=(
                Submission.STATUS.UNOFFICIAL, Submission.STATUS.ERROR, Submission.STATUS.REJECTED,
                Submission.STATUS.INVALIDATED,
            ))
            .values('submitters__user_id', 'exercise_id')
            .annotate(count=Count('id'))
            .annotate_submitter_points('total', revealed_ids)
            .order_by()
        )
        data,fields = aggregate_sheet(
            profiles,
            self.instance.taggings.all(),
            exercises,
            aggr,
            entry.number if entry else "",
        )
        self.renderer_fields = fields
        response = Response(data)
        if isinstance(getattr(request, 'accepted_renderer'), CSVRenderer):
            response['Content-Disposition'] = 'attachment; filename="aggregate.csv"'
        return response

    def get_renderer_context(self):
        context = super().get_renderer_context()
        context['header'] = getattr(self, 'renderer_fields', None)
        return context


class CourseResultsDataViewSet(NestedViewSetMixin,
                               CourseResourceMixin,
                               viewsets.ReadOnlyModelViewSet):
    """
    The `resultsdata` endpoint returns the students' points in the course
    in CSV format.

    Operations
    ----------

    `GET /courses/<course_id>/resultsdata/`:
        returns the points of all users as CSV.

    `GET /courses/<course_id>/resultsdata/<user_id>`:
        returns the points of a specific user as CSV.

    All operations support the following URL parameters for filtering:

    - `filter`: the exercise number as a string, including module and chapter numbers
        (format N.N.N)
    - `category_id`: id of the exercise category
    - `module_id`: id of the course module
    - `exercise_id`: id of the exercise
    - `show_unofficial`: if "true", unofficial submissions are included in the results
    """
    # submission_count, total_points, max_points, (time_usage) / exercise / chapter / module
    permission_classes = api_settings.DEFAULT_PERMISSION_CLASSES + [
        IsCourseAdminOrUserObjIsSelf,
    ]
    filter_backends = (
        IsCourseAdminOrUserObjIsSelf,
    )
    renderer_classes = [
        CSVRenderer,
    ] + api_settings.DEFAULT_RENDERER_CLASSES
    lookup_field = 'user_id'
    lookup_url_kwarg = 'user_id'
    lookup_value_regex = REGEX_INT_ME
    parent_lookup_map = {'course_id': 'enrollment.course_instance.id'}

    point_annotator = "annotate_submitter_points"

    def get_queryset(self):
        if self.action == 'list':
            return self.instance.students
        return self.instance.course_staff_and_students

    def get_search_args(self, request):
        return {
            'number': request.GET.get('filter'),
            'category_id': int_or_none(request.GET.get('category_id')),
            'module_id': int_or_none(request.GET.get('module_id')),
            'exercise_id': int_or_none(request.GET.get('exercise_id')),
            'filter_for_assistant': not self.is_teacher,
       }

    def get_point_options(self, request: Request) -> PointOptions:
        """
        Parse the point inclusion options of the results table from the URL parameters.

        Unofficial and unconfirmed points are excluded by default because the results
        table shows the valid points of the students at the given moment.
        """
        exclude_list = [
            Submission.STATUS.ERROR,
            Submission.STATUS.REJECTED,
            Submission.STATUS.INVALIDATED,
        ]
        show_unofficial = request.GET.get('show_unofficial') == 'true'
        if not show_unofficial:
            exclude_list.append(Submission.STATUS.UNOFFICIAL)
        show_unconfirmed = request.GET.get('show_unconfirmed') == 'true'
        return PointOptions(exclude_list, show_unofficial, show_unconfirmed)

    # pylint: disable-next=arguments-differ unused-argument
    def list(self, request, version=None, course_id=None):
        profiles = self.filter_queryset(self.get_queryset())
        return self.serialize_profiles(request, profiles)
    # pylint: disable-next=arguments-differ unused-argument
    def retrieve(self, request, version=None, course_id=None, user_id=None):
        return self.serialize_profiles(request, [self.get_object()])

    def get_mandatory_group_passers(
            self,
            ids: Iterable[int],
            profiles: QuerySet[UserProfile],
            ) -> MandatoryGroupPassers:
        """
        Return the students of the results table who have passed each mandatory group.

        The submissions of an exercise are hidden if any exercise of its mandatory group
        exists and the student has not passed any of them. A mandatory group is the set of
        exercises sharing the module and the parent of the exercise. Asking this per
        submission from the database makes the query of the results table quadratic in the
        number of submissions, so here the students who have passed each group are fetched
        with a single query per group instead.

        The result stores the students per group, not the hidden exercises per student:
        a course with a thousand students and five hundred exercises whose mandatory groups
        nobody has passed would otherwise build half a million set entries, tens of
        megabytes per request, even though the results table shows only a few of them.
        """
        mandatory_groups: Dict[MandatoryGroup, List[int]] = defaultdict(list)
        for exercise in (
                BaseExercise.objects
                .filter(
                    course_module__course_instance=self.instance,
                    category__confirm_the_level=True,
                )
                .values('course_module_id', 'parent_id', 'id')):
            group = (exercise['course_module_id'], exercise['parent_id'])
            mandatory_groups[group].append(exercise['id'])

        if not mandatory_groups: # there are no mandatory exercises at all
            return MandatoryGroupPassers({}, {})

        group_of_exercise: Dict[int, MandatoryGroup] = {}
        for exercise in BaseExercise.objects.filter(id__in=ids).values('course_module_id', 'parent_id', 'id'):
            group = (exercise['course_module_id'], exercise['parent_id'])
            if group in mandatory_groups:
                group_of_exercise[exercise['id']] = group

        passed_by_group: Dict[MandatoryGroup, Set[int]] = {}
        for group in dict.fromkeys(group_of_exercise.values()):
            passed_by_group[group] = set(
                Submission.objects
                .filter(
                    exercise__in=mandatory_groups[group],
                    # exactly the submitters that are in the results table
                    submitters__in=profiles,
                )
                .exclude_invalidated()
                .passes()
                .values_list('submitters__user_id', flat=True)
            )
        return MandatoryGroupPassers(group_of_exercise, passed_by_group)

    def get_submissions_query(
            self,
            ids: List[int],
            profiles: QuerySet[UserProfile],
            exclude_list: List[str], # Submission.STATUS
            revealed_ids: Iterable[int],
            show_unofficial: bool,
            ) -> SubmissionQuerySet:
        query = (
            Submission.objects
            .filter(exercise__in=ids, submitters__in=profiles)
            .exclude(status__in=(exclude_list))
        )

        query = (
            query
            .values('submitters__user_id', 'exercise_id')
            .annotate(count=Count('id'))
        )

        # Call annotate_best_submitter_points or annotate_submitter_points depending on the selection
        query = getattr(query, self.point_annotator)('total', revealed_ids, show_unofficial)

        return query.order_by()

    def serialize_profiles(self, request: Request, profiles: QuerySet[UserProfile]) -> Response:
        search_args = self.get_search_args(request)
        exercises = self.content.search_exercises(**search_args)
        ids = [e.id for e in exercises]
        points = CachedPoints(self.instance, request.user, self.is_course_staff)
        revealed_ids = get_revealed_exercise_ids(search_args, points)
        options = self.get_point_options(request)
        aggr = self.get_submissions_query(
            ids, profiles, options.exclude_list, revealed_ids, options.show_unofficial)
        if not options.show_unconfirmed:
            # Exclude unconfirmed submissions: a submission is unconfirmed
            # if it has at least one mandatory exercise sibling (including the exercise itself)
            # and none of them have been passed by the student. Hiding works per student and
            # exercise, so it can be done after the submissions have been aggregated.
            passers = self.get_mandatory_group_passers(ids, profiles)
            if passers.group_of_exercise:
                aggr = (
                    row for row in aggr
                    if not passers.is_hidden(row['submitters__user_id'], row['exercise_id'])
                )
        data, fields = aggregate_points(
            profiles,
            self.instance.taggings.all(),
            exercises,
            aggr,
        )
        self.renderer_fields = fields
        response = Response(data)
        if isinstance(getattr(request, 'accepted_renderer'), CSVRenderer):
            response['Content-Disposition'] = 'attachment; filename="aggregate.csv"'
        return response

    def get_renderer_context(self):
        context = super().get_renderer_context()
        context['header'] = getattr(self, 'renderer_fields', None)
        return context


class CourseBestResultsDataViewSet(CourseResultsDataViewSet):
    """
    This is only a temporary experiment to fix the `resultdata` endpoint's performance problems.
    External applications should not depend on this API endpoint
    as this will be eventually removed.

    This is similar to the `resultsdata` endpoint,
    but this endpoint ignores the exercise grading mode.
    The results are returned as if all exercises used the BEST mode
    and the LAST mode is ignored.
    """
    point_annotator = "annotate_best_submitter_points"


def int_or_none(value):
    if value is not None:
        try:
            return int(value)
        except ValueError:
            pass
    return None


def get_revealed_exercise_ids(search_args: Dict[str, Any], points: CachedPoints) -> Set[int]:
    """
    Helper function that returns the IDs of the exercises whose feedback has
    been revealed.
    """
    _, exercises = points.search_entries(**search_args)
    return {
        e.id
        for e in exercises
        if isinstance(e, ExercisePoints) and e.feedback_revealed
    }
