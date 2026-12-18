"""Admin notifications of the upgrade: counts and reasons only, never a file, name or title.

Delivered through ``migration_admin_notify.notify_migration_admin`` (the admin-migration event
path already on the WebSocket quarantine allowlist, because it names no file) to the admin who
started the run. A run started at boot has no such admin and is logged only; the admin page shows
its state and ``pause_reason`` either way.
"""

from __future__ import annotations

from typing import Any

from app.services.embeddings.migration_admin_notify import notify_migration_admin
from app.services.voiceprint_upgrade.repository.runs import RunRow

PAUSED_EVENT = "voiceprint_upgrade_paused"
COMPLETE_EVENT = "voiceprint_upgrade_complete"


def _counts(run: RunRow) -> dict[str, Any]:
    totals = run.totals or {}
    keys = ("total", "done", "skipped_media_missing", "skipped_privacy", "failed", "review")
    return {key: int(totals.get(key, 0)) for key in (*keys, "residuals")}


def run_paused(run: RunRow, detail: dict[str, Any] | None = None) -> None:
    """The run needs a person (model changed or unpinned, verify mismatch, held voices).

    ``detail`` carries counts and uuids only (never a name, title or text).
    """
    notify_migration_admin(
        run.started_by_user_id,
        PAUSED_EVENT,
        {
            "run_uuid": run.uuid,
            "pause_reason": run.pause_reason,
            "totals": _counts(run),
            **(detail or {}),
        },
    )


def run_complete(run: RunRow, summary: dict[str, Any]) -> None:
    """The legacy indexes are gone and every voice is migrated, skipped or queued for review."""
    notify_migration_admin(
        run.started_by_user_id,
        COMPLETE_EVENT,
        {"run_uuid": run.uuid, "totals": _counts(run), **summary},
    )
