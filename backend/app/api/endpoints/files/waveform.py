"""
Audio waveform generation endpoints.

This module provides endpoints for generating waveform visualization data
from audio and video files for use in the frontend player interface.
"""

import logging
import re
from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Response
from fastapi import status
from redis.exceptions import RedisError
from sqlalchemy.orm import Session

from app.api.deps_context import get_current_context
from app.api.endpoints.auth import get_current_active_user
from app.api.endpoints.files.media_less_guard import require_media
from app.core.redis import get_request_redis
from app.db.base import get_db
from app.models.media import MediaFile
from app.models.user import User
from app.services.access.request_context import RequestContext
from app.tasks.media.waveform_generation import trigger_waveform_generation

from .crud import get_media_file_by_uuid

logger = logging.getLogger(__name__)

router = APIRouter()

_RESOLUTION_KEY = re.compile(r"waveform_(\d+)")
# A worker finishes a waveform in seconds; clients re-ask every few seconds meanwhile.
_ENQUEUE_WINDOW_S = 120


def _validate_media_file_for_waveform(db_file: MediaFile) -> None:
    """
    Validate that a media file is suitable for waveform generation.

    Args:
        db_file: The media file to validate

    Raises:
        HTTPException: If the file is not suitable for waveform generation
    """
    require_media(db_file)
    if not db_file.content_type:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File content type unknown",
        )

    is_audio_video = db_file.content_type.startswith("audio/") or db_file.content_type.startswith(
        "video/"
    )

    if not is_audio_video:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File must be audio or video format for waveform generation",
        )

    if db_file.status != "completed":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File is not ready for waveform generation (status: {db_file.status})",
        )


def _stored_waveform(db_file: MediaFile, samples: int) -> dict[str, Any] | None:
    """The stored waveform nearest to ``samples`` points, in the response shape.

    The pipeline and the engine store ``waveform_<N>`` entries carrying ``data``; the older
    ffmpeg task stored the points under ``waveform``. Both are served, so a file the pipeline
    already processed never needs the media object again.

    Returns:
        The entry with ``waveform``, ``file_id`` and ``cached`` set, or ``None`` when the file
        has no usable stored waveform.
    """
    document = db_file.waveform_data
    if not isinstance(document, dict):
        return None
    usable: dict[int, tuple[dict[str, Any], list[int]]] = {}
    for key, entry in document.items():
        resolution = _RESOLUTION_KEY.fullmatch(key)
        if not resolution or not isinstance(entry, dict):
            continue
        points = entry.get("data") or entry.get("waveform")
        if isinstance(points, list) and points:
            usable[int(resolution.group(1))] = (entry, points)
    if not usable:
        return None
    entry, points = usable[min(usable, key=lambda resolution: abs(resolution - samples))]
    result = {name: value for name, value in entry.items() if name not in ("data", "waveform")}
    result.update(
        waveform=list(points), samples=len(points), file_id=str(db_file.uuid), cached=True
    )
    return result


def _queue_generation(db_file: MediaFile, response: Response) -> dict[str, Any]:
    """Answer 202 and queue waveform generation on a worker, once per window per file.

    The request never decodes media: a worker downloads and decodes it, and the client asks
    again.
    """
    file_uuid = str(db_file.uuid)
    try:
        first = bool(
            get_request_redis().set(
                f"waveform_enqueued:{file_uuid}", "1", nx=True, ex=_ENQUEUE_WINDOW_S
            )
        )
    except RedisError:
        # Without the guard a repeat request queues a duplicate; the task skips files that
        # already have a waveform, so the cost is bounded.
        logger.warning("waveform enqueue guard unavailable", exc_info=True)
        first = True
    if first:
        trigger_waveform_generation(file_uuid=file_uuid, skip_existing=True)
    response.status_code = status.HTTP_202_ACCEPTED
    return {"status": "generating", "file_id": file_uuid}


@router.get("/{file_uuid}/waveform")
def get_audio_waveform(
    response: Response,
    file_uuid: str,
    samples: int = Query(1000, description="Number of samples to return", ge=100, le=10000),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, Any]:
    """Serve the stored waveform of an audio or video file.

    Returns 200 with the stored waveform nearest to ``samples`` points. A file without one
    answers 202 and has its waveform generated by a worker; ask again shortly.
    """
    db_file = get_media_file_by_uuid(
        db, file_uuid, current_user.id, bypass=ctx.bypass, organization_id=ctx.org_id
    )
    _validate_media_file_for_waveform(db_file)

    stored = _stored_waveform(db_file, samples)
    return stored if stored is not None else _queue_generation(db_file, response)
