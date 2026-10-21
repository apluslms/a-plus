import json
import logging
from copy import copy
from datetime import datetime
from fractions import Fraction
from typing import Any, List

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import QuerySet
from django.utils.dateparse import parse_datetime
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.request import Request

from .lti_serializers import LTILineItemSerializer, LTIScoresSerializer
from authorization.permissions import OAuth2TokenPermission, OAuth2ScopeChecker
from exercise.models import LTI1p3Exercise, LTIAGSState, Submission
from lib.api.constants import REGEX_INT
from userprofile.models import UserProfile


logger = logging.getLogger('aplus.course')


class CourseLineItemsViewSet(viewsets.ReadOnlyModelViewSet, OAuth2ScopeChecker):
    """
    ViewSet for reading LTI line items associated with a given course.
    Also implements 'scores' action for posting grades related to a line item.
    """
    parent_lookup_map = {'course_id': 'id'}
    lookup_field = 'id'
    lookup_url_kwarg = 'id'
    lookup_value_regex = REGEX_INT
    serializer_class = LTILineItemSerializer
    permission_classes = [OAuth2TokenPermission]
    pagination_class = None

    def check_token_scope(self, scopes: List[str]) -> bool:
        if self.action == 'scores':
            if 'https://purl.imsglobal.org/spec/lti-ags/scope/score' in scopes:
                return True
        else:
            if 'https://purl.imsglobal.org/spec/lti-ags/scope/lineitem.readonly' in scopes:
                return True
        return False

    def get_queryset(self) -> QuerySet[LTI1p3Exercise]:
        return LTI1p3Exercise.objects.filter(
            course_module__course_instance_id=self.kwargs['course_id'],
            lti_service__client_id=self.oauth_client_id,
            lti_service__enabled=True,
        )

    @action(methods=['post'], detail=True, url_path='scores')
    def scores(self, request: Request, *args, **kwargs) -> Response:
        exercise = self.get_object()
        try:
            jsondata = json.loads(request.body)
        except ValueError:
            logger.error("LTI 1.3/scores: request body was not valid JSON")
            return Response('Not valid JSON', status=400)

        serializer = LTIScoresSerializer(data=jsondata)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            user = User.objects.get(pk=int(data.get('userId')))
            submitter = user.userprofile
        except (User.DoesNotExist, UserProfile.DoesNotExist):
            logger.error("LTI 1.3/scores: User (%s) does not exist", data.get('userId'))
            return Response('UserProfile does not exist', status=400)
        except ValueError:
            logger.error("LTI 1.3/scores: Invalid user ID: %s", data.get('userId'))
            return Response('Invalid user ID', status=400)

        logger.info("Received LTI 1.3 'scores' request for exercise %s, user %s", str(exercise), str(user))
        self._record_score(exercise, submitter, data)

        # Note: Moodle appears to expect 200 as response.
        # 204 (as shown in LTI spec example) is not acceptable for Moodle.
        return Response({}, status=200)

    @staticmethod
    def _restore_legacy_state(state: LTIAGSState, submission: Submission) -> None:
        legacy = submission.grading_data.get('lti_ags') if isinstance(submission.grading_data, dict) else None
        if not legacy:
            state.submitted_at = submission.submission_time
            state.completed = submission.is_graded
            return

        pending = legacy.get('pending_submitted_at')
        submitted_at = pending or legacy.get('submitted_at')
        state.timestamp = parse_datetime(legacy['timestamp'])
        state.submitted_at = parse_datetime(submitted_at) if submitted_at else None
        state.completed = submission.is_graded and not pending

    @transaction.atomic
    def _record_score(self, exercise: LTI1p3Exercise, submitter: UserProfile, data: dict[str, Any]) -> None:
        # Insert before reading so SQLite also serializes concurrent writers
        # rather than trying to upgrade competing read transactions to writers.
        LTIAGSState.objects.bulk_create(
            [LTIAGSState(exercise=exercise, submitter=submitter)], ignore_conflicts=True,
        )
        state = LTIAGSState.objects.select_for_update().get(exercise=exercise, submitter=submitter)
        submission = Submission.objects.select_for_update().filter(exercise=exercise, submitters=submitter).first()
        if submission is not None and submission.status == Submission.STATUS.INVALIDATED:
            return
        if state.timestamp is None and submission is not None:
            self._restore_legacy_state(state, submission)
        timestamp = data['timestamp']
        if state.timestamp is not None and timestamp <= state.timestamp:
            return

        activity = data['activityProgress']
        grading = data['gradingProgress']
        submitted_at = (data.get('submission') or {}).get('submittedAt')
        if submitted_at is None and activity in ('Submitted', 'Completed'):
            # Returning from Completed to Submitted can start a new attempt.
            if activity == 'Completed' or not state.completed:
                submitted_at = state.submitted_at
            submitted_at = submitted_at or timestamp
        state.timestamp = timestamp
        state.submitted_at = submitted_at
        state.completed = activity == 'Completed'
        state.save(update_fields=['timestamp', 'submitted_at', 'completed'])

        if submission is not None and submission.force_exercise_points:
            return
        has_score = data.get('scoreGiven') is not None
        if not has_score and activity == 'Initialized' and grading == 'NotReady':
            if submission is not None and submission.grader_id is None:
                self._reset_score(submission)
            return
        if submission is None:
            if submitted_at is None and not has_score:
                return
            submission = Submission.objects.create(exercise=exercise)
            submission.submitters.add(submitter)

        if not has_score:
            if not submission.is_graded and submitted_at is not None:
                submission.submission_time = submitted_at
                submission.save(update_fields=['submission_time', 'status'])
            return
        if not submission.is_graded or grading == 'FullyGraded':
            self._apply_score(submission, data, submitted_at)

    @staticmethod
    def _reset_score(submission: Submission) -> None:
        submission.status = Submission.STATUS.INITIALIZED
        submission.unofficial_submission_type = None
        submission.grade = 0
        submission.base_grade = None
        submission.completion_grade = None
        submission.completion_base_grade = None
        submission.early_submission_bonus_applied = None
        submission.early_submission_bonus_fraction = None
        submission.late_penalty_applied = None
        submission.service_points = 0
        submission.service_max_points = 0
        submission.grading_time = None
        submission.clear_pending()
        submission.save()

    @staticmethod
    def _apply_score(
        submission: Submission,
        data: dict[str, Any],
        submitted_at: datetime | None,
    ) -> None:
        candidate = copy(submission)
        candidate.submission_time = submitted_at or data['timestamp']
        candidate.status = Submission.STATUS.INITIALIZED
        candidate.unofficial_submission_type = None
        completion_base_grade = None
        if 'completion_score' in data:
            completion_base_grade = (
                Fraction(str(data['completion_score'])) * candidate.exercise.max_points
                / Fraction(str(data['scoreMaximum']))
            )
        candidate.set_points(
            data['scoreGiven'], data['scoreMaximum'], allow_extra_credit=True,
            early_bonus=0 if submitted_at is None else None,
            completion_base_grade=completion_base_grade,
        )

        unofficial = candidate.status == Submission.STATUS.UNOFFICIAL
        if submission.is_graded:
            if unofficial and submission.status == Submission.STATUS.READY:
                return
            if unofficial == (submission.status == Submission.STATUS.UNOFFICIAL):
                previous_completion = submission.completion_points
                candidate.completion_grade = max(previous_completion, candidate.completion_points)
                if candidate.grade <= submission.grade:
                    if candidate.completion_grade > previous_completion:
                        submission.completion_grade = candidate.completion_grade
                        submission.save(update_fields=['completion_grade', 'status'])
                    return

        if data['gradingProgress'] == 'FullyGraded':
            candidate.set_ready()
        else:
            candidate.status = Submission.STATUS.INITIALIZED
            candidate.unofficial_submission_type = None
        candidate.grading_time = data['timestamp']
        candidate.save()
