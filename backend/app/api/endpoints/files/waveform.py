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
from app.api.error_handlers import ErrorHandler
from app.core.exceptions import DomainError
from app.core.redis import get_request_redis
from app.db.base import get_db
from app.models.media import MediaFile
from app.models.user import User
from app.services.access.request_context import RequestContext
from app.services.files.file_route_queries import waveform_candidates
from app.services.files.file_route_queries import waveform_counts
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


def _convert_waveform_to_peaks(waveform_data: list[int], height: int) -> list[int]:
    """
    Convert waveform samples to height-based peaks.

    Args:
        waveform_data: List of waveform samples (0-255 range)
        height: Target height in pixels

    Returns:
        List of peak heights
    """
    peaks = []
    for sample in waveform_data:
        peak_height = int((sample / 255.0) * height)
        peaks.append(peak_height)
    return peaks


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


@router.get("/{file_uuid}/waveform/peaks")
def get_audio_waveform_peaks(
    response: Response,
    file_uuid: str,
    width: int = Query(1000, description="Target width in pixels", ge=100, le=10000),
    height: int = Query(100, description="Target height in pixels", ge=50, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, Any]:
    """Peaks for a display size, derived from the stored waveform.

    Answers 202 and queues generation when the file has no stored waveform.
    """
    db_file = get_media_file_by_uuid(
        db, file_uuid, current_user.id, bypass=ctx.bypass, organization_id=ctx.org_id
    )
    _validate_media_file_for_waveform(db_file)

    # Two samples per pixel for better resolution, capped.
    stored = _stored_waveform(db_file, min(width * 2, 4000))
    if stored is None:
        return _queue_generation(db_file, response)

    peaks = _convert_waveform_to_peaks(stored["waveform"], height)
    return {
        "peaks": peaks,
        "duration": stored.get("duration"),
        "width": width,
        "height": height,
        "samples": len(peaks),
        "sample_rate": stored.get("sample_rate"),
        "file_id": stored["file_id"],
    }


@router.post("/{file_uuid}/waveform/generate")
def generate_waveform_for_file(
    file_uuid: str,
    force_regenerate: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, Any]:
    """
    Generate waveform data for a specific file.
    Can be used to create missing waveform data or force regeneration.
    """
    try:
        # Verify user access to the file (tenant-gated via ctx.org_id)
        db_file = get_media_file_by_uuid(
            db,
            file_uuid,
            current_user.id,
            bypass=ctx.bypass,
            organization_id=ctx.org_id,
            min_permission="editor",
        )
        require_media(db_file)
        file_id = db_file.id  # Get internal ID for task trigger

        # Check if file is audio/video
        is_audio_video = db_file.content_type.startswith(
            "audio/"
        ) or db_file.content_type.startswith("video/")

        if not is_audio_video:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="File must be audio or video format",
            )

        # Trigger waveform generation task for this specific file
        task_id = trigger_waveform_generation(
            file_uuid=file_uuid, skip_existing=not force_regenerate
        )

        action = "regeneration" if force_regenerate else "generation"
        return {
            "success": True,
            "message": f"Waveform {action} started for file {file_id}",
            "task_id": task_id,
            "file_id": str(db_file.uuid),  # Use UUID for frontend
            "force_regenerate": force_regenerate,
        }

    except (HTTPException, DomainError):
        raise
    except Exception as e:
        # The real DB/Celery failure is logged, never returned (#859).
        logger.exception(f"Error triggering waveform generation for file {file_uuid}")
        raise ErrorHandler.internal_error("Could not start waveform generation.") from e


@router.post("/waveforms/generate")
def generate_waveforms_for_files(
    force_regenerate: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """
    Generate waveform data for all eligible files that don't have it.
    Only admin users can trigger this operation.
    """
    # Check if user is admin
    if not current_user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only admin users can trigger bulk waveform generation",
        )

    try:
        # Get count of files that would be processed
        files_to_process = waveform_candidates(db, force_regenerate=force_regenerate)

        if not files_to_process:
            return {
                "success": True,
                "message": "No files need waveform generation",
                "files_to_process": 0,
                "task_id": None,
            }

        # Trigger the background task
        task_id = trigger_waveform_generation(file_uuid=None, skip_existing=not force_regenerate)

        logger.info(
            f"User {current_user.id} triggered waveform generation for {len(files_to_process)} files"
        )

        return {
            "success": True,
            "message": f"Waveform generation started for {len(files_to_process)} files",
            "files_to_process": len(files_to_process),
            "task_id": task_id,
            "force_regenerate": force_regenerate,
        }

    except (HTTPException, DomainError):
        # Re-raise deliberate HTTP responses unchanged. The broad handler below turns
        # anything it catches into a 500, which would report a deliberate 401/403/404/422
        # raised inside this block as an internal server error (issue #431).
        raise
    except Exception as e:
        # The real DB/Celery failure is logged, never returned (#859).
        logger.exception("Error triggering waveform generation")
        raise ErrorHandler.internal_error("Could not start waveform generation.") from e


@router.get("/waveforms/status")
def get_waveform_status(
    db: Session = Depends(get_db), current_user: User = Depends(get_current_active_user)
) -> dict[str, Any]:
    """
    Get status of waveform data across all files.
    Shows how many files have/don't have waveform data.
    """
    # Check if user is admin
    if not current_user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only admin users can view waveform status",
        )

    try:
        total_media_files, completed_media_files, files_with_waveforms = waveform_counts(db)
        files_without_waveforms = completed_media_files - files_with_waveforms

        return {
            "total_media_files": total_media_files,
            "completed_media_files": completed_media_files,
            "files_with_waveforms": files_with_waveforms,
            "files_without_waveforms": files_without_waveforms,
            "waveform_coverage_percentage": round(
                (files_with_waveforms / completed_media_files * 100)
                if completed_media_files > 0
                else 0,
                1,
            ),
        }

    except (HTTPException, DomainError):
        # Re-raise deliberate HTTP responses unchanged. The broad handler below turns
        # anything it catches into a 500, which would report a deliberate 401/403/404/422
        # raised inside this block as an internal server error (issue #431).
        raise
    except Exception as e:
        # The real DB failure is logged, never returned (#859).
        logger.exception("Error getting waveform status")
        raise ErrorHandler.internal_error("Could not read waveform generation status.") from e
