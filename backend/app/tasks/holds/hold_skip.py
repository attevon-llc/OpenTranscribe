"""Background content work stands down on a frozen file or a file under takedown.

The ONE task-side backstop of the per-file content tasks (summary, topics, speaker
identification, speaker attributes, re-detection, the attribute backfill), so a new task gets
both rules by calling one function.

* **Legal-hold freeze** (the legal hold design notes). A file is frozen when it is held AND its
  initial processing run has finished. A run already in progress when the hold lands finishes
  (the hold preserves the content as of its end); anything dispatched afterwards (a summary,
  topics, a voice match, an auto-label, a rescan) is a separate write and is skipped, writing
  nothing. ``hold_guard`` decides.
* **Takedown** (D-046, owner ruling 2026-12-21). A quarantined file is refused processing
  whether or not the takedown placed a hold (an organization takedown never does), so every
  answer below is also True for it, and :func:`skipped_for_hold` names the takedown in the
  result. The release produces the missing results: the post-transcription sweep re-runs the
  AI steps, and ``takedown.release_restart`` queues the attribute, auto-label and redaction
  work of a completed file.

This module only opens the session a task needs to ask.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from app.db import session_utils
from app.services.files.file_task_queries import file_id_for_uuid
from app.services.holds.hold_guard import hold_state
from app.services.holds.hold_guard import is_frozen
from app.services.takedown.takedown_record_queries import is_quarantined

logger = logging.getLogger(__name__)

#: ``status`` of a task result that did nothing because the file is frozen.
SKIPPED_LEGAL_HOLD = "skipped_legal_hold"
#: ``status`` of a task result that did nothing because the file is under takedown.
SKIPPED_UNDER_TAKEDOWN = "skipped_under_takedown"


def _file_id(db: Any, file_id: int | None, file_uuid: str | None) -> int | None:
    if file_id is not None:
        return int(file_id)
    if file_uuid is None:
        return None
    return file_id_for_uuid(db, file_uuid)


def _under_takedown(db: Session, file_id: int) -> bool:
    return is_quarantined(db, file_id)


def file_is_frozen(*, file_id: int | None = None, file_uuid: str | None = None) -> bool:
    """Whether content work on the file must stand down: frozen, or under takedown.

    A file that no longer exists is neither.
    """
    with session_utils.session_scope() as db:
        resolved = _file_id(db, file_id, file_uuid)
        return resolved is not None and (_under_takedown(db, resolved) or is_frozen(db, resolved))


def file_is_held(*, file_id: int | None = None, file_uuid: str | None = None) -> bool:
    """Whether the file is held at all, whatever its status, or under takedown.

    For work that REPLACES content (a manual re-run), which a hold refuses even while a run
    is in flight.
    """
    with session_utils.session_scope() as db:
        resolved = _file_id(db, file_id, file_uuid)
        return resolved is not None and (
            _under_takedown(db, resolved) or hold_state(db, resolved).held
        )


def skipped_for_hold(task: str, **ref: Any) -> dict[str, Any]:
    """The result of a task that stood down (and the log line saying why)."""
    file_id = ref.get("file_id")
    file_uuid = ref.get("file_uuid")
    with session_utils.session_scope() as db:
        resolved = _file_id(db, file_id, None if file_id is not None else file_uuid)
        taken_down = resolved is not None and _under_takedown(db, resolved)
    if taken_down:
        logger.info("%s skipped: the file is under a takedown (%s)", task, ref)
        return {"status": SKIPPED_UNDER_TAKEDOWN, **ref}
    logger.info("%s skipped: the file is under a legal hold (%s)", task, ref)
    return {"status": SKIPPED_LEGAL_HOLD, **ref}
