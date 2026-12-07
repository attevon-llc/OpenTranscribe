"""Close the live sessions nobody is talking about any more (issue #69, plan 13.3).

Two kinds, found by the one index ``ix_live_session_state_heartbeat``:

* ``minted`` for more than :data:`MINTED_EXPIRE_S` and never opened: the browser never reached
  the engine. The empty file is removed, which also frees the user's ``max_sessions_per_user``
  slot (an unopened session counts against it until now).
* ``open`` or ``ending`` with no heartbeat or checkpoint for ``live.abandon_after_s``: the engine
  or the connection died. The multipart archive is completed (or aborted), the draft is built
  from the stored checkpoints, the batch pass is started, and the session ends ``abandoned``.
  Nothing recorded at all (no audio, no checkpoint) removes the empty file instead.

A sweep is bounded (``batch`` sessions per kind per tick), pages by keyset cursor, and handles
each session in transactions of its own: no transaction is held across the object-store calls
(``app/tasks/CLAUDE.md``, the session-lifetime rule). A session that fails is logged and
retried on the next tick; the others are not held up. A late ``SessionEnded`` from an engine that
was only slow is refused (the session is no longer live), exactly as a revoked one is.

Celery beat docs (periodic tasks, ``expires``): https://docs.celeryq.dev/en/stable/userguide/periodic-tasks.html
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from datetime import timedelta
from typing import TYPE_CHECKING

from app.models.live_session import CONTROL_STATES
from app.services.live import archive_recovery
from app.services.live import checkpoints
from app.services.live import finalise
from app.services.live import session_queries as q
from app.services.live import sweeper_queries as sq
from app.services.live.archive_keys import archive_key

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

#: A session minted this long ago and never opened is dead (its token lived 60 s).
MINTED_EXPIRE_S = 300
#: Sessions handled per kind in one tick.
DEFAULT_BATCH = 50

SessionFactory = Callable[[], AbstractContextManager["Session"]]
#: Removes a file and everything it owns; ``True`` when it is gone.
DiscardFile = Callable[["Session", int], bool]


@dataclass
class SweepReport:
    """What one tick did."""

    discarded: int = 0
    abandoned: int = 0
    failed: int = 0


def sweep(
    factory: SessionFactory,
    ports: finalise.Ports,
    discard_file: DiscardFile,
    *,
    now: datetime,
    abandon_after_s: int,
    batch: int = DEFAULT_BATCH,
) -> SweepReport:
    """One bounded pass over the stale sessions of every kind."""
    report = SweepReport()
    plan = (
        ("minted", MINTED_EXPIRE_S),
        ("open", abandon_after_s),
        ("ending", abandon_after_s),
    )
    for state, after_s in plan:
        cutoff = now - timedelta(seconds=after_s)
        after: tuple[datetime, int] | None = None
        budget = batch
        while budget > 0:
            with factory() as db:
                page = sq.stale_page(db, state, cutoff, after, min(sq.PAGE_SIZE, budget))
            if not page:
                break
            for stale in page:
                _handle(factory, ports, discard_file, stale, state, cutoff, report)
            budget -= len(page)
            after = (page[-1].last_heartbeat_at, page[-1].id)
    return report


def _handle(
    factory: SessionFactory,
    ports: finalise.Ports,
    discard_file: DiscardFile,
    stale: sq.StaleSession,
    state: str,
    cutoff: datetime,
    report: SweepReport,
) -> None:
    try:
        if state == "minted":
            report.discarded += _discard(factory, discard_file, stale, state, cutoff)
        else:
            outcome = _abandon(factory, ports, discard_file, stale, state, cutoff)
            report.abandoned += outcome == "abandoned"
            report.discarded += outcome == "discarded"
    except Exception:  # boundary: one session never stops the sweep; the next tick retries it
        report.failed += 1
        logger.exception("Sweeping live session %s failed", stale.uuid)


def _discard(
    factory: SessionFactory,
    discard_file: DiscardFile,
    stale: sq.StaleSession,
    state: str,
    cutoff: datetime,
) -> bool:
    """Claim the session, then remove its empty file (the row goes with it, ``ON DELETE CASCADE``)."""
    with factory() as db:
        if not sq.claim_for_discard(db, stale.id, state, cutoff):
            return False
    try:
        with factory() as db:
            removed = discard_file(db, stale.media_file_id)
    except Exception:
        removed = False
        logger.exception("Removing the file of live session %s failed", stale.uuid)
    if not removed:
        with factory() as db:
            sq.release_claim(db, stale.id, state)
        raise RuntimeError("the file of an unopened live session could not be removed")
    return True


def _abandon(
    factory: SessionFactory,
    ports: finalise.Ports,
    discard_file: DiscardFile,
    stale: sq.StaleSession,
    state: str,
    cutoff: datetime,
) -> str:
    """Finish what the engine left: ``abandoned``, ``discarded`` (nothing recorded) or ``skipped``."""
    with factory() as db:
        row = sq.lock_if_stale(db, stale.id, state, cutoff)
        if row is None:
            return "skipped"
        key = stale.archive_key or archive_key(str(q.file_uuid_of(db, stale.media_file_id)))
        duration_s = checkpoints.last_duration_s(db, stale.id)
        has_text = checkpoints.has_checkpoints(db, stale.id)
        db.commit()  # releases the row lock before the object store is touched
    recovered = archive_recovery.complete_or_abort(key)
    if not recovered.object_key and not has_text:
        return "discarded" if _discard(factory, discard_file, stale, state, cutoff) else "skipped"
    ended = finalise.SessionEnd(
        reason="abandoned",
        duration_s=duration_s,
        object_key=recovered.object_key,
        size_bytes=recovered.size_bytes,
        sha256="",
        archive_complete=bool(recovered.object_key),
        tail=(),
        asr_provider="ot-engine",
        asr_model="",
    )
    with factory() as db:
        live = q.get_session_by_uuid_in_states(db, stale.uuid, CONTROL_STATES)
        if live is None:
            return "skipped"
        done = finalise.finalise_session(db, live, ended, ports, final_state="abandoned")
    return "abandoned" if done else "skipped"
