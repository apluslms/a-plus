import logging
import time
from typing import Any, Dict, List, Optional, TYPE_CHECKING

from django.conf import settings
from django.core.cache import cache
from django.http.request import HttpRequest

from lib.cache import CachedAbstract
from lib.remote_page import RemotePageNotModified

if TYPE_CHECKING:
    from course.models import CourseInstance
    from userprofile.models import UserProfile
    from ..models import BaseExercise

logger = logging.getLogger('aplus.cached')

try:
    from lz4.block import compress as _compress, decompress
    def compress(data):
        return _compress(data, compression=1)
except ImportError:
    logger.warning("Unable to import lz4, using a slower zlib instead")
    from zlib import compress as _compress, decompress
    def compress(data):
        return _compress(data, level=1)


class ExerciseCache(CachedAbstract):
    """ Exercise HTML content """
    KEY_PREFIX = "exercisepage"

    def __init__( # pylint: disable=too-many-arguments
            self,
            exercise: 'BaseExercise',
            language: str,
            request: HttpRequest,
            students: List['UserProfile'],
            url_name: str,
            ordinal: Optional[int] = None,
            ) -> None:
        self.exercise = exercise
        self.load_args = [language, request, students, url_name, ordinal]
        super().__init__(exercise, modifiers=[language])

    def _needs_generation(self, data: Optional[Dict[str, Any]]) -> bool:
        if data and 'exercise_version' not in data:
            # Cache entries created before exercise version stamping was added must be refreshed
            # so update detection can work.
            return True
        expires = data['expires'] if data else None
        return not expires or time.time() > expires
    # pylint: disable-next=arguments-differ
    def _generate_data(self, exercise: 'BaseExercise', data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        try:
            page = exercise.load_page(
                *self.load_args,
                # A versionless cache entry must receive a full response. Reusing
                # its timestamp could produce a 304 that can not add the version.
                last_modified=(
                    data['last_modified']
                    if data and 'exercise_version' in data
                    else None
                )
            )

            content = compress(page.content.encode('utf-8'))

            return {
                'head': page.head,
                'content': content,
                'last_modified': page.last_modified,
                'exercise_version': page.exercise_version,
                'expires': page.expires if page.is_loaded else 0,
            }
        except RemotePageNotModified as e:
            if e.expires:
                data['expires'] = e.expires
            return data

    def head(self) -> str:
        return self.data['head']

    def content(self) -> str:
        content = decompress(self.data['content']).decode('utf-8')
        return content

    def exercise_version(self) -> str:
        return self.data.get('exercise_version') or ''

    @classmethod
    def cached_exercise_version(
            cls,
            exercise: 'BaseExercise | int',
            language: str,
            ) -> str:
        """Return a recently cached version without regenerating exercise HTML."""
        raw = cache.get(cls._key(exercise, modifiers=[language]))
        if not isinstance(raw, tuple) or len(raw) != 2:
            return ''
        updated, data = raw
        if updated is None or not isinstance(data, dict):
            return ''
        return data.get('exercise_version') or ''


def invalidate_instance(instance: 'CourseInstance') -> None:
    languages = instance.languages or [code for code, _ in settings.LANGUAGES]
    for module in instance.course_modules.all():
        for exercise in module.learning_objects.all():
            for language in languages:
                ExerciseCache.invalidate(exercise, modifiers=[language])
