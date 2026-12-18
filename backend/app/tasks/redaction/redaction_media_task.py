"""Celery task: render the audio-masked copy of a recording (#1196 phase 2).

A thin client. Everything it does is in ``services/redaction/masked_render.py``; this module only
maps the outcomes onto Celery and releases the dispatch guard the API set. It runs on the
``redaction`` queue; the audio and the video are processed by the engine, never here.
"""

from __future__ import annotations

import logging
from typing import Any

from app.core.celery import celery_app
from app.core.config import settings
from app.core.queues import RedactionPriority
from app.core.task_policy import OneShotTask
from app.services.files.download_events import release_download_prep_guard
from app.services.redaction.export_policy import ExportRedactionNotReadyError

logger = logging.getLogger(__name__)

#: The ``mode`` of the dispatch guard (``download_prep_guard_key``): one render per file and
#: per set of intervals, the fingerprint being the variant.
GUARD_MODE = "audio_mask"


def _announce(
    download_mode: str | None,
    file_uuid: str,
    fingerprint: str,
    *,
    copy: Any = None,
    error: str | None = None,
) -> None:
    """Tell the download SSE stream waiting on this copy how the render ended."""
    if download_mode is None or not file_uuid:
        return
    from app.services.files.download_events import publish_download_event
    from app.services.redaction.masked_media import download_variant
    from app.services.storage.minio_service import get_presigned_download_url

    variant = download_variant(fingerprint)
    if copy is None:
        publish_download_event(
            file_uuid,
            status="error",
            mode=download_mode,
            variant=variant,
            message=error or "Failed to prepare download.",
        )
        return
    url = get_presigned_download_url(
        copy.object_key,
        bucket_name=settings.CACHE_BUCKET_NAME,
        download_filename=copy.download_name,
        content_type=copy.content_type,
    )
    publish_download_event(
        file_uuid,
        status="completed",
        mode=download_mode,
        variant=variant,
        message="Download ready.",
        url=url,
        filename=copy.download_name,
    )


@celery_app.task(
    bind=True,
    name="redaction.render_masked_media",
    base=OneShotTask,
    priority=RedactionPriority.USER_TRIGGERED,
)
def render_masked_media_task(
    self: Any,
    file_id: int,
    user_id: int,
    organization_id: int | None,
    revealed_categories: list[str],
    fingerprint: str,
    file_uuid: str,
    download_mode: str | None = None,
) -> dict[str, Any]:
    """Render the masked copy of ``file_id`` for ``user_id`` and store it in the derived cache.

    Args:
        self: The bound task.
        file_id: Internal media file id.
        user_id: The reader whose policy decides what is silenced (re-resolved here).
        organization_id: The reader's tenant scope.
        revealed_categories: Categories the owner asked to hear; narrowed again at run time.
        fingerprint: The dispatcher's fingerprint, to release its dedup guard and to scope the
            download events.
        file_uuid: The file's public id, the download channel's key.
        download_mode: When the render was asked for by a download, its mode: the result (or the
            failure) is then announced on the file's download channel for the waiting SSE stream.

    Returns:
        ``{"status": "success", "cache_key": ...}``, ``{"status": "skipped"}`` when nothing
        needs silencing any more, or ``{"status": "error", "message": ...}``.
    """
    from app.services.redaction.masked_render import render_masked_media

    try:
        copy = render_masked_media(file_id, user_id, organization_id, revealed_categories)
        if copy is None:
            _announce(download_mode, file_uuid, fingerprint, error="File not found")
            return {"status": "skipped"}
        _announce(download_mode, copy.file_uuid, fingerprint, copy=copy)
        return {"status": "success", "cache_key": copy.object_key}
    except ExportRedactionNotReadyError as exc:
        logger.info("Withholding the masked audio of file %s: %s", file_id, exc)
        _announce(download_mode, file_uuid, fingerprint, error=str(exc))
        return {"status": "error", "message": str(exc)}
    except Exception:
        logger.exception("render_masked_media failed for file %s", file_id)
        _announce(download_mode, file_uuid, fingerprint, error="Failed to prepare download.")
        return {"status": "error", "message": "Failed to render the redacted media."}
    finally:
        release_download_prep_guard(file_id, GUARD_MODE, fingerprint)
