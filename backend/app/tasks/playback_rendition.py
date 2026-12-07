"""``media.create_playback_rendition``: encode a browser-playable copy of an original.

Queued by preprocessing (``transcription/preprocess.py``) only for originals that
``services.playback_rendition.classify_playback`` says no browser plays. It runs on the
CPU queue beside the transcription, not inside it, so it never delays the GPU stage.
Measured on a 60-minute AIFF, the encode is ~1 minute of CPU, which is longer than
preprocessing itself.
"""

from __future__ import annotations

import logging
import os
import tempfile
from typing import Any

from app.core.celery import celery_app
from app.core.queues import CPUPriority
from app.db.session_utils import session_scope
from app.models.media import MediaFile
from app.services.playback_rendition import RENDITION_CONTENT_TYPE
from app.services.playback_rendition import RENDITION_SOURCE_URL_EXPIRE_SECONDS
from app.services.playback_rendition import PlaybackNeed
from app.services.playback_rendition import classify_playback
from app.services.playback_rendition import encode_audio_rendition
from app.services.playback_rendition import probe_media
from app.services.playback_rendition import rendition_object_name

logger = logging.getLogger(__name__)


def _load(file_uuid: str) -> tuple[int, str, str | None, int | None] | None:
    """(id, storage_path, playback_path, audio_stream_index) for the file, or None if gone."""
    with session_scope() as db:
        row = (
            db.query(
                MediaFile.id,
                MediaFile.storage_path,
                MediaFile.playback_path,
                MediaFile.audio_stream_index,
            )
            .filter(MediaFile.uuid == file_uuid)
            .first()
        )
        if row is None or not row.storage_path:
            return None
        return int(row.id), str(row.storage_path), row.playback_path, row.audio_stream_index


def _record(file_id: int, object_name: str) -> bool:
    """Point the row at the stored rendition. False if the row was deleted meanwhile.

    A takedown that ran while the encode did could not tag an object that did not exist yet,
    so the new object takes the file's CURRENT state here. The state is read again after the
    commit, not inside it: a takedown holding the row lock commits after this row's read, and a
    value read before the commit would miss it. ``settle_object_tag`` keeps re-reading and
    correcting until storage and the database agree, and logs an ERROR (naming the missing
    permission) if the tag cannot be written.
    """
    with session_scope() as db:
        media_file = db.query(MediaFile).filter(MediaFile.id == file_id).first()
        if media_file is None:
            return False
        media_file.playback_path = object_name
        db.commit()

    def _quarantined() -> bool:
        with session_scope() as read_db:
            return bool(
                read_db.query(MediaFile.is_quarantined).filter(MediaFile.id == file_id).scalar()
            )

    from app.services.media_revocation import settle_object_tag

    settle_object_tag("playback", object_name, _quarantined, file_label=f"file {file_id}")
    return True


@celery_app.task(
    bind=True,
    name="media.create_playback_rendition",
    priority=CPUPriority.PIPELINE_CRITICAL,
    acks_late=True,
    reject_on_worker_lost=True,
    max_retries=2,
    autoretry_for=(ConnectionError, TimeoutError),
    retry_backoff=True,
    retry_backoff_max=120,
)
def create_playback_rendition_task(self: Any, file_uuid: str) -> dict:
    """Encode, store and record the playback rendition for one media file.

    Idempotent: a file that already has a rendition is left alone, so a reprocess or a
    redelivered message costs nothing. The original is re-probed here rather than
    trusting the dispatcher, because this is the step that spends the CPU.

    Returns:
        ``{"status": ...}``: ``created``, ``exists``, ``not_needed``, ``missing`` or
        ``failed``. A failed encode is not retried: it would fail the same way again,
        and the file still transcribes. It only means the original is what plays.
    """
    loaded = _load(file_uuid)
    if loaded is None:
        return {"status": "missing"}
    file_id, storage_path, playback_path, audio_stream_index = loaded
    if playback_path:
        return {"status": "exists"}

    from app.services.minio_service import delete_file
    from app.services.minio_service import get_file_url
    from app.services.minio_service import upload_file

    object_name = rendition_object_name(storage_path)
    # The engine reads the original by range requests; nothing is downloaded here.
    source = get_file_url(storage_path, expires=RENDITION_SOURCE_URL_EXPIRE_SECONDS)
    with tempfile.TemporaryDirectory(prefix="playback-") as work_dir:
        try:
            probe = probe_media(source)
            need = classify_playback(probe, audio_stream_index)
            if need is PlaybackNeed.NONE:
                return {"status": "not_needed"}
            output = os.path.join(work_dir, "playback.m4a")
            encode_audio_rendition(source, output, probe, audio_stream_index)
        except RuntimeError as e:
            logger.warning("Playback rendition failed for file %s: %s", file_id, e)
            return {"status": "failed"}

        with open(output, "rb") as fh:
            upload_file(fh, os.path.getsize(output), object_name, RENDITION_CONTENT_TYPE)

    if not _record(file_id, object_name):
        # Deleted while encoding: its purge ran before this object existed.
        delete_file(object_name)
        return {"status": "missing"}
    logger.info("Playback rendition (%s) stored for file %s", need.value, file_id)
    return {"status": "created", "need": need.value, "object_name": object_name}
