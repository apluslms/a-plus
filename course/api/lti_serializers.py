import math
from typing import Any

from rest_framework import serializers
from rest_framework.reverse import reverse

from exercise.models import LTI1p3Exercise
from lib.api.constants import LTI_COMPLETION_SCORE


class LTILineItemSerializer(serializers.Serializer):
    """
    Serializer for LTI line item.
    See LTI Assignments and Grades specification, section 3.2.
    """
    # Disabling linter warnings for mixedCase (N815) because the names come from LTI spec.
    id = serializers.SerializerMethodField()
    scoreMaximum = serializers.IntegerField(source='max_points') # noqa: N815
    label = serializers.CharField(source="__str__")
    startDateTime = serializers.DateTimeField(source='course_module.opening_time', allow_null=True) # noqa: N815
    endDateTime = serializers.DateTimeField(source='course_module.closing_time', allow_null=True) # noqa: N815
    resourceLinkId = serializers.CharField(source='get_resource_link_id', allow_null=True) # noqa: N815

    def get_id(self, obj: LTI1p3Exercise) -> str:
        return reverse(
            'api:course-lineitems-detail',
            kwargs={ 'course_id' : str(obj.course_module.course_instance.pk), 'id' : str(obj.pk) },
            request=self.context['request'],
        )


class LTISubmissionSerializer(serializers.Serializer):
    submittedAt = serializers.DateTimeField(required=False, allow_null=True) # noqa: N815


class LTIScoresSerializer(serializers.Serializer):
    """
    Serializer for LTI 'scores' message associated with a line item.
    See LTI Assignments and Grades specification, section 3.4.
    """
    # Disabling linter warnings for mixedCase (N815) because the names come from LTI spec.
    timestamp = serializers.DateTimeField()
    scoreGiven = serializers.FloatField(required=False, allow_null=True, min_value=0) # noqa: N815
    scoreMaximum = serializers.FloatField(required=False, allow_null=True, min_value=0) # noqa: N815
    activityProgress = serializers.CharField() # noqa: N815
    gradingProgress = serializers.CharField() # noqa: N815
    userId = serializers.CharField() # noqa: N815
    submission = LTISubmissionSerializer(required=False, allow_null=True)

    def get_fields(self):
        fields = super().get_fields()
        fields[LTI_COMPLETION_SCORE] = serializers.FloatField(
            source='completion_score', required=False, min_value=0,
        )
        return fields

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        score_given = attrs.get('scoreGiven')
        score_maximum = attrs.get('scoreMaximum')
        if score_given is not None and not math.isfinite(score_given):
            raise serializers.ValidationError({'scoreGiven': 'Must be a finite number.'})
        if score_maximum is not None and not math.isfinite(score_maximum):
            raise serializers.ValidationError({'scoreMaximum': 'Must be a finite number.'})
        if score_given is not None:
            if score_maximum is None:
                raise serializers.ValidationError({'scoreMaximum': 'Required when scoreGiven is provided.'})
            if score_maximum <= 0:
                raise serializers.ValidationError({'scoreMaximum': 'Must be positive when scoreGiven is provided.'})
        completion_score = attrs.get('completion_score')
        if completion_score is not None and (
            score_given is None or not math.isfinite(completion_score) or completion_score > score_given
        ):
            raise serializers.ValidationError({
                LTI_COMPLETION_SCORE: 'Must be a finite number between zero and scoreGiven.',
            })
        return attrs
