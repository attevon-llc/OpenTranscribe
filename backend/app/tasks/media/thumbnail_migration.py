"""
Celery task for migrating existing JPEG thumbnails to optimized WebP format.

This task runs on backend startup and migrates thumbnails for direct uploads only
(source_url is NULL). YouTube/URL downloads are skipped as they already have
optimized thumbnails from the source platform.

**Session-lifetime note** (``app/tasks/CLAUDE.md``): the batch runs in three
phases — read the candidate rows, re-render and re-upload each thumbnail with
**no** session open, then write the new paths back. One session used to wrap the
whole batch, so up to ``batch_size`` presigned reads and MinIO round trips ran
inside a single Postgres transaction holding ``ACCESS SHARE`` on ``media_file``.

**One-time passes** (scale plan 5.2): both chains walk ids upward with a cursor and,
when a pass reaches the end of the library, set a ``SystemSettings`` done flag
(``THUMBNAIL_WEBP_MIGRATION_DONE_KEY`` / ``THUMBNAIL_BACKFILL_DONE_KEY``) whatever the
per-file outcomes, so a file whose generation always fails is not retried on every boot.
Every dispatch runs at ``CPUPriority.MAINTENANCE``: no user is waiting on it.
"""

import io
import logging
from typing import Any
from typing import NotRequired
from typing import TypedDict

import app.core.constants.media as media_constants
from app.core.celery import celery_app
from app.core.exceptions import StorageError
from app.core.queues import CPUPriority
from app.core.task_policy import OneShotTask
from app.db.session_utils import session_scope
from app.models.media import FileStatus
from app.models.media import MediaFile
from app.models.system_settings import SystemSettings
from app.services.media.thumbnail import generate_thumbnail_from_url
from app.services.storage.minio_service import delete_file
from app.services.storage.minio_service import get_file_url
from app.services.storage.minio_service import upload_file

logger = logging.getLogger(__name__)


class _MigrationSummary(TypedDict):
    files_found: int
    files_migrated: int
    files_skipped: int
    files_failed: int
    has_more: bool
    error: NotRequired[str]


def one_time_pass_done(key: str) -> bool:
    """True when the one-time pass named by ``key`` already reached the end of the library.

    A fresh read, never the settings cache: the flag is written by a worker process.
    """
    with session_scope() as db:
        row = db.query(SystemSettings.value).filter(SystemSettings.key == key).first()
    return row is not None and row[0] == "true"


def _mark_pass_done(key: str, description: str) -> None:
    from app.services.system.system_settings_service import set_setting

    with session_scope() as db:
        set_setting(db, key, "true", description)
    logger.info("One-time thumbnail pass %s complete; it will not be dispatched again", key)


@celery_app.task(
    name="migrate_thumbnails_to_webp", base=OneShotTask, bind=True, priority=CPUPriority.ADMIN_BATCH
)
def migrate_thumbnails_to_webp(self: Any, batch_size: int = 20, after_id: int = 0) -> dict:
    """
    Migrate existing JPEG thumbnails to optimized WebP format.

    Only migrates direct uploads (source_url is NULL).
    Skips YouTube/URL downloads which already have optimized thumbnails.
    Uses presigned URLs for efficient streaming - no full video download needed.

    Walks ids upward from ``after_id``: a file that fails stays ``.jpg``, and without the
    cursor more than ``batch_size`` such files made every batch re-select the same rows and
    chain itself forever. The pass that reaches the end sets the done flag.

    Args:
        batch_size: Number of files to process per batch (default: 20)
        after_id: Only consider media files with a larger id.

    Returns:
        Dictionary with migration statistics
    """
    summary: _MigrationSummary = {
        "files_found": 0,
        "files_migrated": 0,
        "files_skipped": 0,
        "files_failed": 0,
        "has_more": False,
    }

    try:
        # Phase 1 — read (DB session open, Postgres only).
        candidates, has_more = _load_migration_batch(batch_size, after_id)
        summary["files_found"] = len(candidates)
        summary["has_more"] = has_more

        # Phase 2 — presign + ffmpeg-free thumbnail render + MinIO upload/delete.
        # NO DB session is held here: a WebP re-render streams the source media
        # over a presigned URL, which is unbounded on a large file.
        migrated: dict[int, str] = {}
        for row in candidates:
            try:
                result, new_path = _migrate_single_thumbnail(row)
                if result == "migrated" and new_path:
                    migrated[row["id"]] = new_path
                    summary["files_migrated"] += 1
                elif result == "skipped":
                    summary["files_skipped"] += 1
                else:
                    summary["files_failed"] += 1
            except Exception:
                # Per-file isolation: counted in files_failed, the batch carries on.
                logger.exception(f"Error migrating thumbnail for file {row['id']}")
                summary["files_failed"] += 1

        # Phase 3 — write (DB session reopened, Postgres only).
        _store_thumbnail_paths(migrated)

        # If there are more files, schedule another batch
        if summary["has_more"]:
            logger.info(
                f"Thumbnail migration batch completed: {summary['files_migrated']} migrated, "
                f"{summary['files_skipped']} skipped, {summary['files_failed']} failed. "
                "Scheduling next batch..."
            )
            migrate_thumbnails_to_webp.apply_async(
                kwargs={"batch_size": batch_size, "after_id": candidates[-1]["id"]},
                priority=CPUPriority.MAINTENANCE,
            )
        else:
            logger.info(
                f"Thumbnail migration completed: {summary['files_migrated']} migrated, "
                f"{summary['files_skipped']} skipped, {summary['files_failed']} failed."
            )
            _mark_pass_done(
                media_constants.THUMBNAIL_WEBP_MIGRATION_DONE_KEY,
                "One-time JPEG to WebP thumbnail migration reached the end of the library",
            )

    except Exception as e:
        logger.exception("Error in thumbnail migration task")
        summary["error"] = str(e)

    return dict(summary)


def _load_migration_batch(batch_size: int, after_id: int = 0) -> tuple[list[dict], bool]:
    """Read one batch of JPEG-thumbnail files, then release the DB session.

    Returns **plain data only** — no ORM instances — so the caller can run the
    presign/render/upload phase with no transaction open. An escaping instance
    would lazy-load during that phase and silently reopen one.

    Only files that (1) have a ``.jpg`` thumbnail, (2) were uploaded directly
    (``source_url IS NULL``) and (3) finished processing are selected.

    Args:
        batch_size: Maximum number of files in the returned batch.
        after_id: Only rows with a larger id, in id order (the chain's cursor).

    Returns:
        ``(batch, has_more)`` where each item is
        ``{"id", "thumbnail_path", "storage_path"}``.
    """
    with session_scope() as db:
        rows = (
            db.query(MediaFile.id, MediaFile.thumbnail_path, MediaFile.storage_path)
            .filter(
                MediaFile.thumbnail_path.like("%.jpg"),
                MediaFile.source_url.is_(None),  # Skip YouTube/URL downloads
                MediaFile.status == FileStatus.COMPLETED,
                MediaFile.id > after_id,
            )
            .order_by(MediaFile.id)
            .limit(batch_size + 1)  # Get one extra to check if there's more
            .all()
        )

    has_more = len(rows) > batch_size
    batch = [
        {
            "id": int(row[0]),
            "thumbnail_path": str(row[1]) if row[1] else "",
            "storage_path": str(row[2]) if row[2] else "",
        }
        for row in rows[:batch_size]
    ]
    return batch, has_more


def _store_thumbnail_paths(new_paths: dict[int, str]) -> None:
    """Point the migrated rows at their new WebP objects in one short session.

    Args:
        new_paths: ``{media_file_id: new_thumbnail_path}``.
    """
    if not new_paths:
        return
    with session_scope() as db:
        for file_id, new_path in new_paths.items():
            db.query(MediaFile).filter(MediaFile.id == file_id).update(
                {"thumbnail_path": new_path}, synchronize_session=False
            )
        db.commit()


def _migrate_single_thumbnail(row: dict) -> tuple[str, str | None]:
    """
    Migrate a single thumbnail from JPEG to WebP.

    Takes plain data and touches no database session: the presigned read, the
    WebP render and the two MinIO calls all run outside any transaction. The
    new path is handed back for the caller's short write phase rather than
    assigned to an ORM instance here.

    Args:
        row: ``{"id", "thumbnail_path", "storage_path"}`` from
            :func:`_load_migration_batch`.

    Returns:
        ``(outcome, new_thumbnail_path)`` where outcome is "migrated",
        "skipped" or "failed"; the path is None unless the outcome is
        "migrated".
    """
    file_id = row["id"]
    old_thumbnail_path = row["thumbnail_path"]

    # Double-check it's a JPEG thumbnail
    if not old_thumbnail_path.endswith(".jpg"):
        return "skipped", None

    # Get the video storage path to generate thumbnail from
    video_path = row["storage_path"]
    if not video_path:
        logger.warning(f"File {file_id} has no storage path, skipping thumbnail migration")
        return "skipped", None

    try:
        # Get presigned URL for the video (valid for 5 minutes)
        presigned_url = get_file_url(video_path, expires=300)

        # Generate new WebP thumbnail from the video URL
        thumbnail_bytes = generate_thumbnail_from_url(presigned_url)

        if not thumbnail_bytes:
            logger.error(f"Failed to generate WebP thumbnail for file {file_id}")
            return "failed", None

        # Create new thumbnail path with .webp extension
        new_thumbnail_path = old_thumbnail_path.rsplit(".", 1)[0] + ".webp"

        # Upload new WebP thumbnail
        upload_file(
            file_content=io.BytesIO(thumbnail_bytes),
            file_size=len(thumbnail_bytes),
            object_name=new_thumbnail_path,
            content_type="image/webp",
        )

        # Delete old JPEG thumbnail. Object keys are unique to one row
        # (uq_media_file_thumbnail_path), so no other row can be pointing at it.
        try:
            delete_file(old_thumbnail_path)
        except StorageError as e:
            # Log but don't fail - the migration succeeded even if cleanup failed
            logger.warning(
                f"Failed to delete old thumbnail {old_thumbnail_path}: {e}", exc_info=True
            )

        logger.info(
            f"Migrated thumbnail for file {file_id}: {old_thumbnail_path} -> {new_thumbnail_path}"
        )
        return "migrated", new_thumbnail_path

    except Exception:
        logger.exception(f"Error migrating thumbnail for file {file_id}")
        return "failed", None


@celery_app.task(
    name="backfill_missing_thumbnails",
    base=OneShotTask,
    bind=True,
    priority=CPUPriority.ADMIN_BATCH,
)
def backfill_missing_thumbnails(self: Any, after_id: int = 0, batch_size: int = 50) -> dict:
    """Regenerate thumbnails for completed video files that have none.

    Covers the rows whose shared legacy thumbnail key was cleared by the v456 revision
    (``uq_media_file_thumbnail_path``). Walks ids upward from ``after_id`` and chains itself,
    so a file whose generation keeps failing is attempted once per run, never in a loop. The
    session is closed before anything is dispatched. The run that reaches the end sets
    ``THUMBNAIL_BACKFILL_DONE_KEY`` whatever the per-file outcomes, so later boots skip it.

    Args:
        after_id: Only consider media files with a larger id.
        batch_size: Files dispatched per run.

    Returns:
        ``{"dispatched", "has_more", "last_id"}``.
    """
    with session_scope() as db:
        rows = (
            db.query(MediaFile.id, MediaFile.user_id, MediaFile.storage_path)
            .filter(
                MediaFile.id > after_id,
                MediaFile.status == FileStatus.COMPLETED,
                MediaFile.thumbnail_path.is_(None),
                MediaFile.content_type.like("video/%"),
                MediaFile.storage_path != "",
            )
            .order_by(MediaFile.id)
            .limit(batch_size + 1)
            .all()
        )
    has_more = len(rows) > batch_size
    batch = [(int(r[0]), int(r[1]), str(r[2])) for r in rows[:batch_size]]

    from app.tasks.media.thumbnail import generate_thumbnail_task

    for file_id, user_id, storage_path in batch:
        generate_thumbnail_task.apply_async(
            args=(file_id, user_id, storage_path), priority=CPUPriority.MAINTENANCE
        )
    last_id = batch[-1][0] if batch else after_id
    if has_more:
        backfill_missing_thumbnails.apply_async(
            kwargs={"after_id": last_id, "batch_size": batch_size},
            priority=CPUPriority.MAINTENANCE,
        )
    else:
        _mark_pass_done(
            media_constants.THUMBNAIL_BACKFILL_DONE_KEY,
            "One-time missing-thumbnail backfill reached the end of the library",
        )
    return {"dispatched": len(batch), "has_more": has_more, "last_id": last_id}
