"""Presigned-upload completion endpoint (Phase 2 PR #2 of the timing plan).

Flow:

    1. Browser POSTs /files/prepare with use_presigned=true and gets back
       ``{file_id, task_id, upload_url, storage_path}``.
    2. Browser PUTs the raw bytes directly to MinIO via ``upload_url``.
    3. Browser POSTs /files/complete with the ``file_id`` + ``task_id`` and
       any client-side timing markers.
    4. This endpoint verifies the object exists, computes imohash, dispatches
       the transcription pipeline, and returns the file record.

See ``docs-site/docs/developer-guide/pipeline-timing.md`` for the marker reference.
"""

from __future__ import annotations

import contextlib
import logging
from typing import Any
from typing import Literal

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi import status
from minio.error import MinioException
from minio.error import S3Error
from pydantic import BaseModel
from pydantic import Field
from redis.exceptions import RedisError
from sqlalchemy.orm import Session
from urllib3.exceptions import HTTPError

from app.api.deps_context import refuse_under_support_grant
from app.api.endpoints.auth import get_current_active_user
from app.core.enums import FileStatus
from app.core.exceptions import DomainError
from app.core.exceptions import StorageError
from app.core.locked_settings import effective_whisper_model
from app.db.base import get_db
from app.legal.processing_gate import check_processing_allowed_for_file
from app.legal.processing_gate import mark_file_refused
from app.legal.processing_gate import refusal_error
from app.models.media import MediaFile
from app.models.user import User
from app.services.files.file_route_queries import get_owned_file_by_uuid
from app.services.files.file_status import set_media_file_status
from app.services.local_models.model_choice import require_servable_whisper_model
from app.services.privacy import file_consent
from app.services.takedown.takedown_processing_hold import refuse_if_under_takedown
from app.utils import benchmark_timing

logger = logging.getLogger(__name__)

router = APIRouter()


class UploadedPart(BaseModel):
    """One finished part of a browser-side multipart upload."""

    part_number: int = Field(..., ge=1, description="1-based part number")
    etag: str = Field(..., description="ETag the storage backend returned for the part")


class CompleteUploadRequest(BaseModel):
    """Payload for POST /files/complete.

    ``task_id`` is the application task_id we handed out from /prepare so the
    client-side timing markers land in the same benchmark hash. All
    ``*_ms`` fields are epoch-millisecond timestamps measured client-side;
    they are optional but strongly recommended so the timing report can
    show the full client → server → done wall-clock.

    ``upload_id`` marks the multipart flow (issue #327): the object does not
    exist until its parts are assembled, so completion happens here, before the
    existing verify → fingerprint → dispatch tail runs unchanged.
    """

    file_id: str = Field(..., description="UUID of the MediaFile from /prepare")
    task_id: str | None = Field(
        default=None, description="Application task_id from /prepare response"
    )
    file_hash: str | None = Field(
        default=None,
        description="Client-computed content fingerprint (imohash); see PrepareUploadRequest",
    )
    file_size: int | None = Field(default=None, description="Client-observed size in bytes")
    upload_id: str | None = Field(default=None, description="Multipart upload_id from /prepare")
    parts: list[UploadedPart] | None = Field(
        default=None, description="Uploaded parts; omitted means read them back from storage"
    )
    # Optional client-side timing markers (epoch-ms)
    client_hash_start_ms: int | None = None
    client_hash_end_ms: int | None = None
    client_put_start_ms: int | None = None
    client_put_end_ms: int | None = None
    # Per-file pipeline overrides (same semantics as the legacy upload path)
    skip_summary: bool | None = False
    whisper_model: str | None = None
    disable_diarization: bool | None = Field(
        default=None,
        description=(
            "Skip speaker diarization for this file. Overrides what /files/prepare recorded."
        ),
    )
    voiceprint_consent: Literal["granted", "declined"] | None = Field(
        default=None,
        description=(
            "Restrict-only: 'declined' is applied, 'granted' never widens what /files/prepare "
            "recorded (ignored, not an error, because clients retry this call)."
        ),
    )


def _record_client_markers(task_id: str | None, req: CompleteUploadRequest) -> None:
    """Convert client-side epoch-ms markers into float-second hash entries.

    Keeps the Redis hash schema uniform: every marker is float seconds.
    """
    if not task_id:
        return
    for name, val in (
        ("client_hash_start", req.client_hash_start_ms),
        ("client_hash_end", req.client_hash_end_ms),
        ("client_put_start", req.client_put_start_ms),
        ("client_put_end", req.client_put_end_ms),
    ):
        if val is not None and val > 0:
            benchmark_timing.mark(task_id, name, val / 1000.0)


def _assemble_multipart(req: CompleteUploadRequest, object_name: str) -> None:
    """Turn the uploaded parts into the final object.

    The client's part list is used when it sent one and the bucket's own list
    otherwise, so a completion whose response was lost in transit can be retried:
    the second attempt reads the parts back rather than failing on an empty list.
    A genuinely dead ``upload_id`` surfaces as 400 here instead of the misleading
    "no object at storage_path" the next step would raise.
    """
    from app.services.files import multipart_upload

    parts = [{"part_number": p.part_number, "etag": p.etag} for p in (req.parts or [])]
    try:
        if not parts:
            parts = multipart_upload.list_uploaded_parts(object_name, req.upload_id or "")
        if not parts:
            raise ValueError("multipart upload has no parts")
        multipart_upload.complete_upload(object_name, req.upload_id or "", parts)
    except Exception as e:
        # Leave the upload for the abort path / lifecycle rule rather than
        # aborting here: a retry of /complete is the cheap recovery, and
        # aborting would throw away gigabytes the client could still assemble.
        # The MinIO S3Error detail (bucket/host/internal path) is logged with a
        # traceback, never returned to the caller (#859).
        logger.exception(f"Multipart completion failed for {object_name}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Could not complete the multipart upload.",
        ) from e


def _fingerprint_object(task_id: str | None, storage_path: str, size: int) -> str | None:
    """Compute the server-side imohash of an uploaded object.

    Module-level, and called with **no transaction open**: this is a ranged read
    against MinIO, and it used to run on the request session — holding
    ``ACCESS SHARE`` on ``media_file`` for the length of a network round trip on
    every presigned upload (``app/tasks/CLAUDE.md``).

    Args:
        task_id: Benchmark task id for the timing marker, if any.
        storage_path: Object key to fingerprint.
        size: The object's size in bytes, as observed by storage.

    Returns:
        The fingerprint, or None when it could not be computed (non-fatal).
    """
    from app.services.files.imohash_service import compute_from_minio

    try:
        with benchmark_timing.stage(task_id, "imohash"):
            return compute_from_minio(storage_path, size=size)
    except S3Error as e:
        logger.warning(f"imohash for {storage_path} failed (non-fatal): {e}", exc_info=True)
        return None


def _read_header_or_503(file_id: str, storage_path: str) -> bytes:
    """Range-read the object header for signature validation; storage failure is a 503.

    Content that could not be validated is not accepted (OWASP file upload guidance).
    The row survives so the documented idempotent retry of /complete can validate it.
    """
    from app.api.overload_response import retry_after_headers
    from app.services.storage.objects import range_read
    from app.utils.file_validation import HEADER_READ_SIZE

    try:
        return range_read(storage_path, 0, HEADER_READ_SIZE)
    except (MinioException, HTTPError, OSError) as read_err:
        logger.error(f"header read for validation of {file_id} failed: {read_err}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not validate the upload against storage. Please retry.",
            headers=retry_after_headers(),
        ) from read_err


def _verify_object_landed(
    request: CompleteUploadRequest, db: Session, db_file: MediaFile, storage_path: str
) -> int:
    """Confirm the uploaded object exists in storage and return its observed size.

    Assembles a multipart upload first when the object is absent. Raises 503 on a
    storage outage (the row survives for a retry of /complete) and 400, after
    dropping the orphan row, when the presigned PUT never completed.
    """
    from urllib3.exceptions import MaxRetryError

    from app.services.storage.objects import object_exists_and_size

    # Verify the object actually landed in MinIO — trust but verify. A confirmed
    # NoSuchKey (None) means the presigned PUT never completed; anything else
    # (MinIO restart, network hiccup) must NOT be treated the same way (B1) — a
    # transient storage outage is not proof the bytes are missing, and the row
    # must survive for the documented idempotent retry of /complete.
    #
    # Two distinct failure shapes both count as "storage outage" here: minio-py
    # raises S3Error for a server-side error response (5xx/malformed XML), but
    # when MinIO is unreachable entirely (container down, network partition) the
    # request never gets an HTTP response at all — urllib3's PoolManager retries
    # internally and then raises urllib3.exceptions.MaxRetryError, which is NOT
    # an S3Error and previously propagated as an unhandled 500 instead of the
    # intended 503-please-retry.
    try:
        minio_size = object_exists_and_size(storage_path)

        # A multipart upload has no object until its parts are assembled. Doing this
        # only when the object is absent makes a retried /complete idempotent: the
        # second call sees the finished object and skips straight to verification.
        if minio_size is None and request.upload_id:
            _assemble_multipart(request, storage_path)
            minio_size = object_exists_and_size(storage_path)
    except (S3Error, MaxRetryError) as e:
        logger.error(f"Storage outage verifying upload {storage_path}: {e}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not verify the upload against storage. Please retry.",
        ) from e
    if minio_size is None:
        # The presigned PUT never completed, so the prepared row is an orphan.
        # Drop it (parity with the legacy path's failure cleanup) so it doesn't
        # linger in the gallery as a stuck PENDING upload.
        db.delete(db_file)
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"No MinIO object at {storage_path} — presigned PUT did not complete successfully"
            ),
        )
    if request.file_size and abs(minio_size - int(request.file_size)) > 0:
        logger.warning(
            f"size mismatch for {request.file_id}: client={request.file_size} server={minio_size}"
        )
    return minio_size


@router.post(
    "/complete", response_model=dict[str, Any], dependencies=[Depends(refuse_under_support_grant)]
)
def complete_upload(
    request: CompleteUploadRequest,
    http_request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Finalize a presigned upload and dispatch the transcription pipeline.

    Three phases, and the split is load-bearing: the row is located and its
    identifying columns are read as **plain data**, the request transaction is
    then ended, and every object-storage round trip that follows (multipart
    assembly, existence check, header read, fingerprint) runs with no
    transaction open. All of it used to sit inside the request's read
    transaction — multipart assembly of a 15 GB upload included.
    """
    from app.api.endpoints.files.upload import _update_file_hash
    from app.services.files.upload_dispatch import dispatch_upload_pipeline_or_mark_error

    benchmark_timing.mark(request.task_id, "http_request_received")
    _record_client_markers(request.task_id, request)

    # Locate the prepared MediaFile — must belong to the caller.
    db_file = get_owned_file_by_uuid(db, request.file_id, current_user.id)
    if not db_file:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"MediaFile {request.file_id} not found for user",
        )
    if not db_file.storage_path:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="MediaFile has no storage_path (was /prepare called with use_presigned=true?)",
        )
    # A row taken down since /prepare takes no content (D-046): refused before anything is read.
    refuse_if_under_takedown(db_file)
    # The legal processing gate, for the file owner. The bytes are already stored (the setting
    # changed after /prepare), so the row is marked ERROR with the refusal code, not left pending.
    refusal = check_processing_allowed_for_file(db, db_file)
    if refusal is not None:
        mark_file_refused(db, int(db_file.id), refusal)
        raise refusal_error(refusal)

    # Per-file voiceprint consent may only be tightened here (issue #1356).
    file_consent.restrict_at_complete(db, db_file, request.voiceprint_consent, int(current_user.id))

    # Reject an unservable model before the storage phase does any work. One recorded at
    # /prepare is re-checked (and dropped if the deployment has since locked model choice)
    # when dispatch reads it back; this checks only a model sent with /complete.
    whisper_model: str | None = require_servable_whisper_model(
        effective_whisper_model(request.whisper_model, http_request), db
    )

    # Everything the storage phase needs, as plain data — then end the read
    # transaction. Nothing between here and the write phase touches Postgres
    # except the two failure paths, which re-open one to drop the orphan row.
    storage_path = str(db_file.storage_path)
    filename = str(db_file.filename)
    declared_content_type = str(db_file.content_type) if db_file.content_type else ""
    organization_id = db_file.organization_id
    db.commit()

    minio_size = _verify_object_landed(request, db, db_file, storage_path)

    # Enforce the upload ceiling against the size MinIO ACTUALLY observed, not the size
    # the client declared at /prepare. The declared value only gates minting the
    # presigned URL; the object is written browser→MinIO directly, so this is the first
    # authoritative number and the only place an oversized upload can be caught
    # (issue #284 A0.12). Delete the object and the row rather than leaving either behind.
    from app.api.endpoints.files.upload import validate_file_size_for_tenant

    try:
        validate_file_size_for_tenant(minio_size, organization_id)
    except (HTTPException, DomainError):
        logger.warning(
            "Rejecting oversized upload %s: %d bytes exceeds the ceiling",
            request.file_id,
            minio_size,
        )
        from app.services.storage.objects import delete_file

        with contextlib.suppress(Exception):
            delete_file(storage_path)
        db.delete(db_file)
        db.commit()
        raise

    # Magic-byte validation — parity with the legacy path. The bytes went
    # browser→MinIO directly, so verify the object's real signature matches
    # its declared content_type before dispatching it to the GPU pipeline.
    # We range-read only a small header (never the whole object). Fail closed
    # on a CONFIRMED mismatch (delete object + row, 400), and on a header we could
    # not read (retryable 503, row kept): unvalidated content is not accepted.
    header_bytes = _read_header_or_503(request.file_id, storage_path)
    if header_bytes is not None and declared_content_type:
        from app.utils.file_validation import validate_uploaded_file

        is_valid, validation_detail = validate_uploaded_file(
            header_bytes, declared_content_type, filename
        )
        benchmark_timing.mark(request.task_id, "http_validation_end")
        if not is_valid:
            from app.services.storage.objects import delete_file

            logger.warning(f"Rejecting presigned upload {request.file_id}: {validation_detail}")
            try:
                delete_file(storage_path)
            except StorageError:
                logger.exception("cleanup of rejected object failed (non-fatal)")
            db.delete(db_file)
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"File content does not match its declared type: {validation_detail}",
            )

    # Server-side imohash fingerprint — the last object-storage read, and still
    # outside any transaction.
    fingerprint = _fingerprint_object(request.task_id, storage_path, minio_size)

    # Write phase. Update the row to reflect the landed file; the pending
    # attributes set here (file_size, status, summary_status, imohash) stay on
    # the session-managed instance after commit because we don't need any
    # server-assigned columns — skipping db.refresh() saves one SELECT
    # round-trip per presigned upload.
    _update_file_hash(db_file, request.file_hash, filename)
    if fingerprint:
        db_file.imohash = fingerprint
    db_file.file_size = minio_size
    if request.skip_summary:
        db_file.summary_status = "disabled"
    set_media_file_status(db_file, FileStatus.PENDING)
    # Snapshot the per-file model BEFORE commit so resolving it doesn't trigger
    # an expire-on-commit refetch (we deliberately skip db.refresh() here).
    db.commit()

    # Fire the thumbnail + transcription pipeline via the shared dispatch tail
    # (same call the legacy path uses). The thumbnail runs concurrently so the
    # gallery shows it via the live file_updated refresh during processing, and
    # the pre-minted task_id keeps every downstream marker in one benchmark hash.
    # A dispatch failure here leaves the row visible at ERROR rather than stuck
    # at PENDING forever (issue #905) — this route previously had no handling at
    # all around this call, so any dispatch exception propagated as a bare 500
    # with the row unreachable by orphan_upload_sweeper (it skips a PENDING row
    # whose object exists).
    dispatch_upload_pipeline_or_mark_error(
        db,
        db_file,
        user_id=current_user.id,
        whisper_model=whisper_model,
        disable_diarization=True if request.disable_diarization else None,
        task_id=request.task_id,
    )

    # Product metric: file accepted via direct upload (API process). The
    # watch-source path dispatches in a worker, whose registry is never scraped.
    from app.core.metrics import files_uploaded_total

    files_uploaded_total.labels(source="upload").inc()

    benchmark_timing.mark(request.task_id, "http_response_end")

    # Invalidate caches so gallery picks up the new file
    try:
        from app.services.system.redis_cache_service import redis_cache

        redis_cache.invalidate_user_files(current_user.id)
    except RedisError as cache_err:
        logger.warning(f"Cache invalidation failed (non-critical): {cache_err}", exc_info=True)

    return {
        "file_id": str(db_file.uuid),
        "task_id": request.task_id,
        "status": db_file.status.value if db_file.status else "pending",
        "file_size": minio_size,
        "imohash": db_file.imohash,
    }
