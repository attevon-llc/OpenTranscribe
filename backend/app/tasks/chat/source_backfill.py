"""One-time backfill of derived-answer provenance (issue #1213).

Answers written before a reply inherited the recordings of the answers it replayed link only to
their own recordings. This walks every conversation once, in id order, ~500 per batch with one
commit per batch (``services/chat/source_backfill``), and sets a system-settings flag when the
whole table is done, so it never runs again. Same shape as ``tasks/files/imohash_recompute``:
dispatched at startup by ``startup/maintenance._run_chat_source_backfill`` (gated by the flag) and
self-rescheduling. Every batch stores its cursor, so a restart resumes where it stopped instead of
at conversation one, and every statement is idempotent, so a repeated batch is harmless.

Not an Alembic step: it is data repair, it can be slow, and a deployment with no chat history
finishes in one empty batch. It never opens a session across anything but its own SQL.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.exc import OperationalError

from app.core.celery import celery_app
from app.core.queues import CeleryQueues
from app.core.queues import UtilityPriority
from app.core.task_policy import OneShotTask
from app.db.session_utils import session_scope
from app.services.chat import source_backfill
from app.services.system.system_settings_service import get_setting_bool
from app.services.system.system_settings_service import get_setting_int
from app.services.system.system_settings_service import set_setting

logger = logging.getLogger(__name__)

#: Set when the whole table has been walked; the startup trigger and every batch check it.
FLAG_KEY = "chat_derived_sources_backfill_complete"
#: The last conversation id a finished batch covered (resume point after a restart).
CURSOR_KEY = "chat_derived_sources_backfill_cursor"

DEFAULT_BATCH_SIZE = 500

#: A database error (a deadlock, a dropped connection, a row written under the batch) reschedules
#: the SAME cursor with a doubling countdown, this many times in a row; a batch that then runs
#: starts the count again. After that the chain stops and the next restart's dispatch resumes it.
MAX_RETRIES = 5
RETRY_BASE_SECONDS = 30
RETRY_MAX_SECONDS = 600


@celery_app.task(
    name="chat.source_backfill",
    base=OneShotTask,
    bind=True,
    priority=UtilityPriority.BACKGROUND,
)
def backfill_chat_sources(
    self: Any,
    batch_size: int = DEFAULT_BATCH_SIZE,
    after_id: int | None = None,
    attempt: int = 0,
) -> dict:
    """Backfill one batch of conversations, then schedule the next or set the flag.

    Args:
        self: The bound Celery task instance.
        batch_size: Conversations per batch.
        after_id: Cursor; ``None`` resumes from the stored one (0 on the first run).
        attempt: Consecutive database failures so far (set by the retry, never by a caller).

    Returns:
        Per-batch counts (``stopped`` when the flag was already set).
    """
    summary: dict[str, Any] = {"last_id": after_id or 0, "has_more": False, "conversations": 0}
    try:
        with session_scope() as db:
            if get_setting_bool(db, FLAG_KEY, False):
                summary["stopped"] = "already_complete"
                return summary
            cursor = after_id if after_id is not None else get_setting_int(db, CURSOR_KEY, 0)
            result = source_backfill.run_batch(db, cursor, batch_size)
            set_setting(
                db, CURSOR_KEY, str(result.last_id), "Chat provenance backfill: last conversation"
            )
            if not result.has_more:
                set_setting(
                    db, FLAG_KEY, "true", "One-time chat derived-source provenance backfill done"
                )
            db.commit()
        summary.update(
            last_id=result.last_id,
            has_more=result.has_more,
            conversations=result.conversations,
            inherited=result.inherited,
            withdrawn=result.withdrawn,
            stripped=result.stripped,
        )
        logger.info(
            "chat source backfill batch through conversation %s: %d inherited, %d withdrawn, "
            "%d stripped",
            result.last_id,
            result.inherited,
            result.withdrawn,
            result.stripped,
        )
        if result.has_more:
            backfill_chat_sources.apply_async(
                kwargs={"batch_size": batch_size, "after_id": result.last_id},
                queue=CeleryQueues.UTILITY,
            )
    except (OperationalError, IntegrityError) as exc:
        _retry_or_stop(summary, exc, batch_size, attempt)
    except Exception as exc:
        logger.exception("chat source backfill failed: %s", type(exc).__name__)
        summary["error"] = type(exc).__name__
    return summary


def _retry_or_stop(summary: dict[str, Any], exc: Exception, batch_size: int, attempt: int) -> None:
    """Reschedule from the stored cursor after a database error, a bounded number of times."""
    name = type(exc).__name__
    if attempt >= MAX_RETRIES:
        logger.error("chat source backfill gave up after %d database errors: %s", attempt, name)
        summary["error"] = name
        return
    countdown = min(RETRY_BASE_SECONDS * 2**attempt, RETRY_MAX_SECONDS)
    logger.warning(
        "chat source backfill hit a database error (%s); retry %d of %d in %d s",
        name,
        attempt + 1,
        MAX_RETRIES,
        countdown,
    )
    backfill_chat_sources.apply_async(
        kwargs={"batch_size": batch_size, "after_id": None, "attempt": attempt + 1},
        queue=CeleryQueues.UTILITY,
        countdown=countdown,
    )
    summary["retry"] = attempt + 1
