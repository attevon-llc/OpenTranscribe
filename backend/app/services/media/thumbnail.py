"""Video thumbnails, drawn by the engine's media child.

The backend chooses the seek point and the thumbnail settings (``core.constants``
``THUMBNAIL_*``); the engine runs v0.7.0's filter chain (sample, drop black frames, pick the most
representative, scale down, WebP) in its sandboxed ffmpeg child (``MediaService.Thumbnail``, decision
record DR-4). Nothing in the backend decodes a frame.
"""

import logging

from app.core.constants.media import THUMBNAIL_BLACK_PERCENT
from app.core.constants.media import THUMBNAIL_CANDIDATE_FRAMES
from app.core.constants.media import THUMBNAIL_DEFAULT_SEEK_SECONDS
from app.core.constants.media import THUMBNAIL_ENGINE_TIMEOUT_S
from app.core.constants.media import THUMBNAIL_MAX_DIMENSION
from app.core.constants.media import THUMBNAIL_MAX_SEEK_SECONDS
from app.core.constants.media import THUMBNAIL_QUALITY_WEBP
from app.core.constants.media import THUMBNAIL_SAMPLE_FPS
from app.core.constants.media import THUMBNAIL_SEEK_FRACTION
from app.engine_client import media as engine_media
from app.engine_client.errors import EngineError

logger = logging.getLogger(__name__)


def thumbnail_seek_seconds(duration: float | None) -> float:
    """Pick the input-seek point for a thumbnail from the media duration.

    A small fraction into the file (capped) skips opening slates; unknown or very short media
    keep the 1 s default, and the seek never reaches the end.
    """
    if duration is None or duration <= 0:
        return THUMBNAIL_DEFAULT_SEEK_SECONDS
    seek = min(
        max(duration * THUMBNAIL_SEEK_FRACTION, THUMBNAIL_DEFAULT_SEEK_SECONDS),
        THUMBNAIL_MAX_SEEK_SECONDS,
    )
    return min(seek, duration / 2)


def generate_thumbnail_from_url(
    presigned_url: str, duration: float | None = None, timestamp: float | None = None
) -> bytes | None:
    """A WebP thumbnail of the video behind ``presigned_url``, from the engine.

    Args:
        presigned_url: Presigned GET URL of the video; the engine reads it by range requests.
        duration: Media duration in seconds when known, used to choose the seek point.
        timestamp: Seek point in seconds (default: derived from ``duration``).

    Returns:
        The WebP bytes, or None when the media has no frame or the engine could not draw one
        (logged; a missing thumbnail never fails the caller).
    """
    settings = engine_media.ThumbnailSettings(
        seek_s=thumbnail_seek_seconds(duration) if timestamp is None else timestamp,
        sample_fps=THUMBNAIL_SAMPLE_FPS,
        candidate_frames=THUMBNAIL_CANDIDATE_FRAMES,
        black_percent=THUMBNAIL_BLACK_PERCENT,
        max_dimension=THUMBNAIL_MAX_DIMENSION,
        quality=THUMBNAIL_QUALITY_WEBP,
    )
    try:
        return engine_media.thumbnail(
            engine_media.presigned_source(presigned_url),
            settings,
            timeout_s=THUMBNAIL_ENGINE_TIMEOUT_S,
        )
    except EngineError as exc:
        logger.warning("The engine drew no thumbnail: %s", exc)
        return None
