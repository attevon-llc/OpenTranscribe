"""Render the audio-masked copy of a recording and store it in the derived cache (#1196).

The worker half of phase 2 (``tasks/redaction_media_task.py`` is its thin Celery entry). The
backend only decides and moves bytes: the intervals come from :mod:`masked_media`, the engine's
``MediaService.Redact`` does the decode, the mute or tone, the AAC encode and the video stream
copy, and the result is uploaded under the ``derived/`` prefix so the existing lifecycle rule, delete and
erasure sweeps cover it (``VideoProcessingService._masked_video_cache_keys``).

Two rules from the text exports apply unchanged. The reader's policy is re-resolved HERE, at run
time, never carried in the task message (an admin who tightens the floor between the click and
the render is obeyed; the message holds only category names). And a scan that has not finished
refuses the render rather than producing a copy that looks masked and is not.
"""

from __future__ import annotations

import logging
import tempfile
from dataclasses import dataclass
from pathlib import Path

from app.db.session_utils import session_scope
from app.engine_client.media import presigned_source
from app.engine_client.media_redact import redact_media
from app.services.media.video_processing_service import VideoProcessingService
from app.services.redaction.config import resolve_effective_config
from app.services.redaction.export_policy import ExportRedactionNotReadyError
from app.services.redaction.export_policy import export_masking_is_pending
from app.services.redaction.masked_media import CONTAINER_VIDEO
from app.services.redaction.masked_media import MaskedMediaPlan
from app.services.redaction.masked_media import audio_mask_applies
from app.services.redaction.masked_media import download_filename
from app.services.redaction.masked_media import is_maskable_media
from app.services.redaction.masked_media import plan_masked_media
from app.services.redaction.redaction_queries import get_media_file
from app.services.storage.minio_bucket_admin import MinIOService
from app.services.storage.minio_service import get_internal_presigned_url
from app.utils.audio_stream import effective_audio_index

logger = logging.getLogger(__name__)

#: AAC bitrate of the masked copy, kb/s: transparent for speech at a small size.
MASKED_AUDIO_BITRATE_KBPS = 128
#: Encode timeout floor. The measured cost is ~1 minute of CPU per hour of audio (the
#: engine's ``-aac_coder fast``), so the budget is scaled by duration on top of this.
ENCODE_TIMEOUT_FLOOR_SECONDS = 600


@dataclass(frozen=True)
class RenderedCopy:
    """A stored masked copy and what a download of it is called."""

    object_key: str
    content_type: str
    download_name: str
    file_uuid: str
    fingerprint: str


@dataclass(frozen=True)
class MaskedCopyJob:
    """What rendering one reader's masked copy needs, read with no session held after it."""

    file_id: int
    file_uuid: str
    filename: str
    storage_path: str
    audio_index: int
    duration: float
    plan: MaskedMediaPlan


def masked_copy_job(
    file_id: int, user_id: int, organization_id: int | None, revealed_categories: list[str]
) -> MaskedCopyJob | None:
    """The masked copy this reader would be served, decided now (DB only, one short session).

    Args:
        file_id: Internal media file id.
        user_id: The reader whose policy decides what is silenced.
        organization_id: The tenant scope whose floor applies.
        revealed_categories: Categories the owner asked to hear. Narrowed again here: never
            more than the policy lets this reader reveal now, and nothing under ``export_locked``.

    Returns:
        The job, or ``None`` when nothing needs silencing for this reader (the policy does not
        mask audio, or no interval of this file is masked).

    Raises:
        ExportRedactionNotReadyError: The file's span scan has not finished.
    """
    with session_scope() as db:
        media_file = get_media_file(db, file_id)
        if media_file is None or not is_maskable_media(media_file):
            return None
        cfg = resolve_effective_config(db, user_id, organization_id=organization_id)
        if not audio_mask_applies(cfg):
            return None
        if export_masking_is_pending(cfg, getattr(media_file, "redaction_status", None)):
            raise ExportRedactionNotReadyError(
                "Content redaction has not finished for this file, so its audio could not be masked."
            )
        revealed = (
            set()
            if cfg.export_locked
            else set(revealed_categories) & (cfg.enabled_categories - cfg.locked_categories)
        )
        plan = plan_masked_media(db, media_file, cfg, revealed=revealed)
        if plan is None:
            return None
        return MaskedCopyJob(
            file_id=file_id,
            file_uuid=str(media_file.uuid),
            filename=str(media_file.filename),
            storage_path=str(media_file.storage_path),
            audio_index=effective_audio_index(media_file.audio_stream_index),
            duration=float(media_file.duration or 0),
            plan=plan,
        )


def render_copy(job: MaskedCopyJob, user_id: int) -> RenderedCopy | None:
    """Render (or find in the derived cache) the copy ``job`` describes. No session is held.

    Returns:
        The stored copy, or ``None`` when a takedown removed it while it rendered.

    Raises:
        EngineError: The engine failed (``MediaUnavailableError`` when none serves the render).
    """
    plan = job.plan
    service = VideoProcessingService(MinIOService())
    key = service.audio_mask_cache_key(job.file_id, job.filename, plan.fingerprint, plan.container)
    copy = RenderedCopy(
        key,
        plan.content_type,
        download_filename(job.filename, plan.container),
        job.file_uuid,
        plan.fingerprint,
    )
    if service.is_video_cached(key):
        return copy
    timeout_s = ENCODE_TIMEOUT_FLOOR_SECONDS + job.duration * 0.25
    with tempfile.TemporaryDirectory(prefix="amask-") as scratch:
        out_path = Path(scratch) / f"masked.{plan.container}"
        with out_path.open("wb") as out:
            redact_media(
                presigned_source(get_internal_presigned_url(job.storage_path)),
                out,
                intervals=plan.intervals,
                style=plan.style,
                audio_stream_index=job.audio_index,
                copy_video=plan.container == CONTAINER_VIDEO,
                bitrate_kbps=MASKED_AUDIO_BITRATE_KBPS,
                timeout_s=timeout_s,
            )
        service.minio_service.upload_file(
            file_path=str(out_path),
            bucket_name=service.cache_bucket,
            object_name=key,
            content_type=plan.content_type,
        )
    # A takedown that landed during the render listed this file's derived copies before this
    # one existed: delete it again rather than leave it addressable.
    from app.services.takedown.media_revocation_cache import remove_if_quarantined

    if remove_if_quarantined([job.file_id], key, requester_id=user_id):
        return None
    logger.info("Rendered the audio-masked copy of file %s (%s)", job.file_id, plan.fingerprint)
    return copy


def render_masked_media(
    file_id: int, user_id: int, organization_id: int | None, revealed_categories: list[str]
) -> RenderedCopy | None:
    """Render and store the masked copy this reader would be served; its cache key.

    Phase 1 (:func:`masked_copy_job`, DB only) then phase 2 (:func:`render_copy`, storage and
    engine, no session held).

    Returns:
        The stored copy, or ``None`` when nothing needs silencing for this reader any more (the
        policy changed, or there are no spans in this file) or a takedown removed the copy.

    Raises:
        ExportRedactionNotReadyError: The file's span scan has not finished.
        EngineError: The engine failed (``MediaUnavailableError`` when none serves the render).
    """
    job = masked_copy_job(file_id, user_id, organization_id, revealed_categories)
    return None if job is None else render_copy(job, user_id)
