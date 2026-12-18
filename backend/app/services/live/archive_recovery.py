"""Finish or discard the archive of a live session whose engine stopped (issue #69).

The segmented archive (``live-parts/<file_uuid>/``) needs no recovery here: the parts are complete
objects and ``archive_assembly`` lays them out whenever the session ends, however it ends. What is
left in this module is the discard of both roots, and :func:`complete_or_abort` for the legacy
multipart archive, kept for the one release a rolling upgrade can still produce it (removed in
the release after v0.8.0, together with the sweeper's call to it).

The legacy engine wrote ``live/<file_uuid>/audio.wav`` by multipart upload (``persist.rs``). When it
dies, the parts already uploaded are still in the bucket: this completes them so the audio the
session did record becomes the file's recording, or aborts the upload when nothing usable was
written. The unfinished upload is found by listing the object's uploads, never from the
checkpoint: the checkpoint is at most 30 s old, the bucket is the truth (the same rule
``multipart_upload.list_uploaded_parts`` states for the browser's uploads).

MinIO removes an unfinished upload once it is older than ``api stale_uploads_expiry`` (24 h,
pinned in compose; lifecycle rules do not act on multipart uploads), so recovery has that
deadline on the bundled store; on AWS S3 only a bucket ``AbortIncompleteMultipartUpload`` rule
ends one (docs-site ``operations/engine-preview.md``).

The v0.8.0 live transcription design notes names boto3 for this; the repository has one storage client
(``minio_service.minio_client``) and a multipart module over it, so this uses that
(``multipart_upload``'s module docstring gives the reason).

The WAV header keeps the engine's placeholder data length (``0xFFFFFFFF``); the engine's decoder
reads to the end of the file. Re-uploading part 1 with the true length is not done: whether a
part can be overwritten on the deployed store is unproven.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from app.core.exceptions import StorageError
from app.services.files import multipart_upload
from app.services.live.archive_keys import archive_key
from app.services.live.archive_keys import parts_prefix
from app.services.live.archive_keys import wav_archive_key
from app.services.storage.minio_service import STORAGE_UNAVAILABLE_ERRORS
from app.services.storage.minio_service import delete_file
from app.services.storage.minio_service import delete_prefix
from app.services.storage.minio_service import object_exists_and_size

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RecoveredArchive:
    """What is in the bucket for a session after recovery.

    Attributes:
        object_key: The finished object, ``""`` when there is none.
        size_bytes: Its size, ``0`` with none.
    """

    object_key: str
    size_bytes: int


NO_ARCHIVE = RecoveredArchive("", 0)


def contiguous_prefix(parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The parts numbered ``1..k`` with no gap; later parts would leave a hole in the audio."""
    kept: list[dict[str, Any]] = []
    for expected, part in enumerate(sorted(parts, key=lambda p: p["part_number"]), start=1):
        if part["part_number"] != expected:
            break
        kept.append(part)
    return kept


def complete_or_abort(object_key: str) -> RecoveredArchive:
    """Complete the unfinished upload of ``object_key`` or abort it; report what exists.

    An object already complete (the engine died after completing it, before telling the API) is
    reported as it is. Every other unfinished upload of the key is aborted so its parts stop
    billing.

    Raises:
        STORAGE_UNAVAILABLE_ERRORS: The bucket could not be read; the caller retries later.
    """
    completed = False
    for upload_id in multipart_upload.incomplete_upload_ids(object_key):
        parts = contiguous_prefix(multipart_upload.list_uploaded_parts(object_key, upload_id))
        if parts and not completed:
            multipart_upload.complete_upload(object_key, upload_id, parts)
            completed = True
        else:
            multipart_upload.abort_upload(object_key, upload_id)
    size = object_exists_and_size(object_key)
    if size is None:
        return NO_ARCHIVE
    return RecoveredArchive(object_key, size)


def discard_assembled(file_uuid: str) -> None:
    """Abort any unfinished upload of the assembled archive and delete it, in either format.

    The FLAC recording, and the WAV one (a legacy multipart upload or an assembly before FLAC).
    Best effort: a failure is logged and the leftover is the orphan sweep's (and the erasure
    receipt's) to remove and count.
    """
    for key in (archive_key(file_uuid), wav_archive_key(file_uuid)):
        try:
            multipart_upload.abort_uploads_for_object(key)
            delete_file(key)
        except (*STORAGE_UNAVAILABLE_ERRORS, StorageError):  # cleanup never fails the caller
            logger.warning("Could not discard the assembled archive %s", key, exc_info=True)


def discard_parts(file_uuid: str) -> None:
    """Delete every segment the engine wrote under ``live-parts/<file uuid>/`` (best effort)."""
    try:
        delete_prefix(parts_prefix(file_uuid))
    except (*STORAGE_UNAVAILABLE_ERRORS, StorageError):
        logger.warning("Could not discard the live parts of file %s", file_uuid, exc_info=True)


def discard_engine_archive(file_uuid: str) -> None:
    """Discard everything the engine's session left: the parts, and the assembled or legacy object.

    Used when the recording is replaced (the browser's copy), revoked or erased.
    """
    discard_parts(file_uuid)
    discard_assembled(file_uuid)
