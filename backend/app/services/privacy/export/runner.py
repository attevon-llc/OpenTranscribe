"""Run one export job: build the archive, upload it, record the outcome (issues #1132, #796).

The Celery shell is ``tasks/privacy_export_task.py``. The phases never overlap a session with the
network: a short session claims the job, the archive is built page by page (each page in its own
session, ``export/builder.py``), the upload runs with no session open, and a last short session
records the result. Re-running a job that is already ``ready`` does nothing; re-running a
``running`` one rebuilds and overwrites the same object key (the job is idempotent).

Failure codes stored on the row are fixed words, never an exception's text: ``too_large``,
``subject_gone``, ``storage_unavailable``, ``timeout``, ``failed``.
"""

from __future__ import annotations

import logging
import tempfile
import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Any

from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.core.config import settings
from app.core.exceptions import StorageError
from app.core.exceptions import StorageUnavailableError
from app.db.session_utils import session_scope
from app.services.accounts import user_queries
from app.services.privacy import export_collect_queries
from app.services.privacy import export_queries
from app.services.privacy.export import builder
from app.services.privacy.export import service
from app.services.privacy.export.archive_schema import as_scope
from app.services.privacy.export.collect import ExportTarget
from app.services.privacy.export.writer import ExportTooLargeError
from app.services.storage.minio_service import STORAGE_UNAVAILABLE_ERRORS
from app.services.storage.minio_service import delete_file
from app.services.storage.minio_service import ensure_bucket_exists
from app.services.storage.minio_service import minio_client
from app.services.storage.minio_service import storage_failure

logger = logging.getLogger(__name__)


def _claim(export_uuid: str) -> tuple[int, ExportTarget, int] | None:
    """Move the job to ``running``; its target and retention hours, or None when nothing to do."""
    with session_scope() as db:
        row = export_queries.get_by_uuid(db, uuid_pkg.UUID(export_uuid))
        if row is None or row.status not in ("pending", "running"):
            return None
        user = user_queries.get_user_by_id(db, row.user_id)
        profile_uuid: str | None = None
        if row.speaker_profile_id is not None:
            profile = export_collect_queries.profile_by_id(db, row.speaker_profile_id)
            profile_uuid = str(profile.uuid) if profile is not None else None
        if user is None or (row.scope == "profile" and profile_uuid is None):
            export_queries.mark_failed(db, int(row.id), "subject_gone")
            return None
        export_queries.mark_running(db, int(row.id))
        target = ExportTarget(
            user_id=int(user.id),
            user_uuid=str(user.uuid),
            scope=as_scope(str(row.scope)),
            organization_id=row.organization_id,
            profile_id=row.speaker_profile_id,
            profile_uuid=profile_uuid,
        )
        return int(row.id), target, service.retention_hours(db)


def _fail(export_id: int, code: str) -> None:
    with session_scope() as db:
        export_queries.mark_failed(db, export_id, code)


def _audit_completed(
    export_uuid: str, target: ExportTarget, counts: dict[str, int], size: int
) -> None:
    audit_logger.log(
        event_type=AuditEventType.PRIVACY_EXPORT_COMPLETED,
        outcome=AuditOutcome.SUCCESS,
        user_id=target.user_id,
        target_user_id=target.user_id,
        organization_id=target.organization_id,
        details={
            "export_uuid": export_uuid,
            "scope": target.scope,
            "size_bytes": size,
            "counts": counts,
        },
    )


def _upload(path: Path, key: str) -> None:
    ensure_bucket_exists()
    try:
        # fput_object switches to a multipart upload for a large file (MinIO Python SDK docs).
        minio_client.fput_object(
            settings.MEDIA_BUCKET_NAME, key, str(path), content_type=service.ARCHIVE_CONTENT_TYPE
        )
    except STORAGE_UNAVAILABLE_ERRORS as exc:
        raise storage_failure("uploading an export archive", exc) from exc


def run_export(export_uuid: str, *, final_attempt: bool = True) -> dict[str, Any]:
    """Build and store one export. Never raises on a recorded failure.

    Args:
        export_uuid: The ``privacy_export`` row.
        final_attempt: False lets a storage outage propagate so the task retries; on the last
            attempt it is recorded as ``storage_unavailable``.
    """
    claimed = _claim(export_uuid)
    if claimed is None:
        return {"status": "skipped"}
    export_id, target, hours = claimed
    key = service.object_key(target.user_uuid, export_uuid)
    with tempfile.TemporaryDirectory(prefix="ot-export-") as scratch:
        path = Path(scratch) / "archive.zip"
        try:
            built = builder.build_archive(target, path, now=datetime.now(UTC))
            _upload(path, key)
        except ExportTooLargeError:
            _fail(export_id, "too_large")
            return {"status": "failed", "code": "too_large"}
        except LookupError:
            _fail(export_id, "subject_gone")
            return {"status": "failed", "code": "subject_gone"}
        except StorageError as exc:
            if isinstance(exc, StorageUnavailableError) and not final_attempt:
                raise
            logger.error("Export %s: storage failed: %s", export_uuid, type(exc).__name__)
            _fail(export_id, "storage_unavailable")
            return {"status": "failed", "code": "storage_unavailable"}
        except Exception as exc:
            logger.error("Export %s failed: %s", export_uuid, type(exc).__name__, exc_info=True)
            _fail(export_id, "failed")
            return {"status": "failed", "code": "failed"}
    with session_scope() as db:
        moved = export_queries.mark_ready(
            db,
            export_id,
            object_key=key,
            size_bytes=built.archive.size_bytes,
            sha256=built.archive.sha256,
            counts=built.counts,
            expires_at=datetime.now(UTC) + timedelta(hours=hours),
        )
    if not moved:
        # The job was failed or expired while it ran; the object must not outlive its row.
        delete_file(key)
        return {"status": "skipped"}
    _audit_completed(export_uuid, target, built.counts, built.archive.size_bytes)
    return {"status": "ready", "size_bytes": built.archive.size_bytes}
