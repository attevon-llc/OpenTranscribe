"""One-time playback migration: retire stored ``.playback.m4a`` renditions, backfill profiles.

v0.8.0 plays on demand (the media playback design notes). Two self-chaining
passes, dispatched at startup like the thumbnail migrations (``app/startup/maintenance.py``):

* ``media.retire_legacy_playback_renditions``: for every row whose ``playback_path`` is a stored
  rendition, probe the original and store its profile, delete the object and NULL ``playback_path``.
  Its last batch starts the backfill.
* ``media.backfill_playback_profiles``: probe every other file that has an original and no profile.

Both page by ``media_file.id`` cursor (``queries.legacy_rendition_page`` / ``profileless_page``),
are idempotent, and set a ``SystemSettings`` done flag when they reach the end of the library
whatever the per-file outcomes, so a file that can never be probed is not retried on every boot.
Three phases per batch (``app/tasks/CLAUDE.md``): read the rows, probe and delete with no session
open, write the results. Every dispatch runs at ``CPUPriority.MAINTENANCE``.
"""

from __future__ import annotations

import logging
from typing import Any

import app.core.constants.playback as playback_constants
from app.core.celery import celery_app
from app.core.queues import CPUPriority
from app.core.task_policy import OneShotTask
from app.db.session_utils import session_scope
from app.services.playback import queries
from app.services.playback.decision import build_profile
from app.services.playback.probe import probe_original
from app.services.storage.minio_service import delete_file
from app.services.storage.minio_service import get_internal_presigned_url
from app.services.system import system_settings_service

logger = logging.getLogger(__name__)

_PROBE_URL_TTL_SECONDS = 600


def _profile_of(row: queries.MigrationRow) -> dict[str, Any] | None:
    """Probe the original of ``row``; ``None`` when it cannot be probed (the file stays NULL)."""
    if not row.storage_path:
        return None
    try:
        url = get_internal_presigned_url(row.storage_path, expires=_PROBE_URL_TTL_SECONDS)
        return build_profile(probe_original(url), row.audio_stream_index)
    except Exception:  # per-file isolation: one unreadable original never stops the pass
        logger.warning("Cannot probe file %s for playback", row.id, exc_info=True)
        return None


def _mark_done(key: str, description: str) -> None:
    with session_scope() as db:
        system_settings_service.set_setting(db, key, "true", description)
    logger.info("Playback pass %s complete; it will not be dispatched again", key)


@celery_app.task(name="media.retire_legacy_playback_renditions", base=OneShotTask)
def retire_legacy_playback_renditions(
    batch_size: int = playback_constants.PLAYBACK_MIGRATION_BATCH, after_id: int = 0
) -> dict[str, int]:
    """Retire one batch of stored renditions, then chain the next batch (or the backfill)."""
    with session_scope() as db:
        rows = queries.legacy_rendition_page(db, after_id, batch_size)

    retired: list[tuple[queries.MigrationRow, dict[str, Any] | None]] = []
    failed = 0
    for row in rows:
        profile = _profile_of(row)
        try:
            delete_file(str(row.playback_path))
        except Exception:  # the object stays and the row keeps pointing at it: retried next boot
            logger.warning("Cannot delete legacy rendition of file %s", row.id, exc_info=True)
            failed += 1
            continue
        retired.append((row, profile))

    if retired:
        with session_scope() as db:
            for row, profile in retired:
                queries.clear_legacy_rendition(db, row.id, str(row.playback_path), profile)

    if len(rows) == batch_size:
        retire_legacy_playback_renditions.apply_async(
            kwargs={"batch_size": batch_size, "after_id": rows[-1].id},
            priority=CPUPriority.MAINTENANCE,
        )
    else:
        _mark_done(
            playback_constants.PLAYBACK_LEGACY_RETIRE_DONE_KEY,
            "One-time retirement of stored playback renditions reached the end of the library",
        )
        backfill_playback_profiles.apply_async(priority=CPUPriority.MAINTENANCE)
    return {"found": len(rows), "retired": len(retired), "failed": failed}


@celery_app.task(name="media.backfill_playback_profiles", base=OneShotTask)
def backfill_playback_profiles(
    batch_size: int = playback_constants.PLAYBACK_MIGRATION_BATCH, after_id: int = 0
) -> dict[str, int]:
    """Probe one batch of files that have no playback profile, then chain the next batch."""
    with session_scope() as db:
        rows = queries.profileless_page(db, after_id, batch_size)

    profiles = [(row, _profile_of(row)) for row in rows]
    stored = [(row, profile) for row, profile in profiles if profile is not None]
    if stored:
        with session_scope() as db:
            for row, profile in stored:
                queries.store_profile_if_missing(db, row.id, profile)

    if len(rows) == batch_size:
        backfill_playback_profiles.apply_async(
            kwargs={"batch_size": batch_size, "after_id": rows[-1].id},
            priority=CPUPriority.MAINTENANCE,
        )
    else:
        _mark_done(
            playback_constants.PLAYBACK_PROFILE_BACKFILL_DONE_KEY,
            "One-time playback profile backfill reached the end of the library",
        )
    return {"found": len(rows), "stored": len(stored), "failed": len(rows) - len(stored)}
