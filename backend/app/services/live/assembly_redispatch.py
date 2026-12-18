"""Queue the assembly again for a session whose recording never got written (issue #69).

``finalise_session`` queues ``live.assemble_archive`` once, after the session is committed as
over. That message can be lost (a broker flush, a worker that died after taking it and was not
redelivered, an API process killed between the commit and the publish), and a task that
exhausted its retries during a long storage outage leaves the parts in place with no recording.
The parts are the evidence: while ``live-parts/<file uuid>/`` exists for a file whose session is
over, not revoked and not held, and whose ``storage_path`` is still empty, someone owes that file
an assembly.

The sweep lists the parts prefixes (one entry per file; the listing is the truth, as in
``archive_orphans``), asks Postgres about those files in bounded batches and queues the assembly
for each session that has gone :data:`STALE_AFTER_S` without a queueing (the end, or the last time
this sweep queued it, ``archive.assembly_queued_at``). Queueing is safe to repeat: the assembly is
deterministic, attaches the recording under a row lock and starts the batch pass once. A session
whose assembly was refused for good (``archive.assembly_error``, an overlap or a recording no WAV
can hold) is not queued again; the browser's backup (``/recover``) is its way out.
"""

from __future__ import annotations

import itertools
import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from datetime import timedelta
from typing import TYPE_CHECKING

from app.services.live import archive_orphans
from app.services.live import assembly_queries as aq

if TYPE_CHECKING:
    import uuid as uuid_pkg

    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

#: Longer than the task's own retry schedule at its common end (8 retries, backoff capped at
#: 15 min), so a task that is merely waiting for the store is not doubled by this sweep.
STALE_AFTER_S = 1800
#: The ``archive`` key holding the time this sweep last queued the assembly (ISO 8601, UTC).
QUEUED_AT = "assembly_queued_at"
#: File uuids asked of Postgres in one statement.
BATCH = 500
#: Assemblies queued in one tick at most; the next tick carries on.
MAX_QUEUED = 50

SessionFactory = Callable[[], AbstractContextManager["Session"]]


@dataclass
class RedispatchReport:
    """What one tick did."""

    examined: int = 0
    queued: int = 0
    failed: int = 0


def _last_queued(pending: aq.PendingAssembly) -> datetime | None:
    """When the assembly was last queued: the later of the session's end and this sweep's mark."""
    marks = [pending.ended_at]
    mark = (pending.archive or {}).get(QUEUED_AT)
    if mark:
        try:
            marks.append(datetime.fromisoformat(str(mark)))
        except ValueError:
            logger.warning(
                "Ignoring an unreadable %s on live session %s", QUEUED_AT, pending.session_uuid
            )
    known = [m for m in marks if m is not None]
    return max(known) if known else None


def _due(pending: aq.PendingAssembly, cutoff: datetime) -> bool:
    if (pending.archive or {}).get("assembly_error"):
        return False
    last = _last_queued(pending)
    return last is None or last < cutoff


def sweep(
    factory: SessionFactory,
    assemble: Callable[[str], str],
    *,
    now: datetime,
    stale_after_s: int = STALE_AFTER_S,
    list_parts: Callable[[], set[uuid_pkg.UUID]] = archive_orphans.listed_parts_uuids,
    batch: int = BATCH,
    max_queued: int = MAX_QUEUED,
) -> RedispatchReport:
    """One bounded pass: queue the assembly of every session that is owed one and is stale.

    Args:
        factory: Opens a database session (committed on exit).
        assemble: Queues ``live.assemble_archive`` for a session uuid; returns the task id.
        now: The clock (a parameter so a test fixes it).
        stale_after_s: How long a session may go without a queueing before it is queued again.
        list_parts: The file uuids that have segments under ``live-parts/``.
        batch: File uuids per database statement.
        max_queued: Sessions queued at most in this tick.

    Raises:
        STORAGE_UNAVAILABLE_ERRORS: The bucket could not be listed; the next tick tries again.
    """
    report = RedispatchReport()
    cutoff = now - timedelta(seconds=stale_after_s)
    for chunk in itertools.batched(sorted(list_parts()), batch):
        with factory() as db:
            pending = aq.pending_assemblies(db, list(chunk))
        report.examined += len(pending)
        queued_ids: list[int] = []
        for owed in pending:
            if not _due(owed, cutoff):
                continue
            if report.queued >= max_queued:
                break
            try:
                assemble(str(owed.session_uuid))
            except (
                Exception
            ):  # boundary: one session never stops the sweep; the next tick retries it
                report.failed += 1
                logger.exception(
                    "Queueing the assembly of live session %s failed", owed.session_uuid
                )
                continue
            queued_ids.append(owed.session_id)
            report.queued += 1
            logger.warning("Queued the assembly of live session %s again", owed.session_uuid)
        _remember_queued(factory, queued_ids, now, report)
        if report.queued >= max_queued:
            break
    return report


def _remember_queued(
    factory: SessionFactory, session_ids: list[int], now: datetime, report: RedispatchReport
) -> None:
    """Stamp the sessions just queued, in one statement; a failed stamp only means a repeat next tick."""
    if not session_ids:
        return
    try:
        with factory() as db:
            aq.merge_archive_many(db, session_ids, {QUEUED_AT: now.isoformat()})
    except Exception:  # boundary: the assemblies are queued, and queueing again is safe
        report.failed += len(session_ids)
        logger.exception("Stamping %d queued assemblies failed", len(session_ids))
