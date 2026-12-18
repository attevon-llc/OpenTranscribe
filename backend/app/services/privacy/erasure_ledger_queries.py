"""SQL of the erasure ledger's reads (#1354, #1355, #1104).

The repository layer of :mod:`app.services.privacy.erasure_ledger_service`, which re-exports the
public names. Every function takes the session first and never commits. Plans:
``tests/unit/privacy/test_erasure_ledger_plans.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement
from sqlalchemy import Select
from sqlalchemy import and_
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.erasure import ErasureLedgerEntry

#: Ledger actor kinds of an administrator's account removal (issue #1104).
ADMIN_ACTOR_KINDS = ("super_admin", "org_admin")

#: Rows per round trip when the whole ledger's uuids are streamed.
_UUID_PAGE = 2000


def journalled_uuids(db: Session) -> Iterator[str]:
    """Every ledger entry's uuid, streamed (``yield_per``): one column, never whole rows.

    https://docs.sqlalchemy.org/en/20/orm/queryguide/api.html#fetching-large-result-sets-with-yield-per
    """
    for (u,) in db.query(ErasureLedgerEntry.uuid).yield_per(_UUID_PAGE):
        yield str(u)


def owners_pending_removal() -> Select[Any]:
    """``SELECT user_id`` of accounts whose administrator removal waits out its grace period.

    The sharing resolvers use it so a removed member's files stay unreachable by others.
    """
    return select(ErasureLedgerEntry.subject_user_id).where(
        ErasureLedgerEntry.subject_type == "user",
        ErasureLedgerEntry.status == "deferred",
        ErasureLedgerEntry.deferred_reason == "grace_period",
        ErasureLedgerEntry.actor_kind.in_(ADMIN_ACTOR_KINDS),
        ErasureLedgerEntry.subject_user_id.is_not(None),
    )


def _is_open_grace() -> ColumnElement[bool]:
    return and_(
        ErasureLedgerEntry.status == "deferred",
        ErasureLedgerEntry.deferred_reason == "grace_period",
    )


def open_entries(db: Session, *, limit: int) -> list[ErasureLedgerEntry]:
    """Entries the reconciliation sweep still owes work on, oldest request first.

    Everything that is not finished: ``pending`` (including the row a crashed worker
    left behind), ``deferred`` (a legal hold or a store outage), and ``failed``. Excluded:
    ``cancelled`` (withdrawn) and ``deferred`` / ``grace_period`` (a self-service request,
    which :func:`due_grace_entries` hands to the executor once ``scheduled_for`` passes, and
    which must NEVER be retried as an ordinary deferral before then).
    """
    return (
        db.query(ErasureLedgerEntry)
        .filter(
            ErasureLedgerEntry.status.notin_(("complete", "cancelled")),
            ~_is_open_grace(),
        )
        .order_by(ErasureLedgerEntry.requested_at.asc(), ErasureLedgerEntry.id.asc())
        .limit(limit)
        .all()
    )


def due_grace_entries(
    db: Session, *, limit: int, now: datetime | None = None
) -> list[ErasureLedgerEntry]:
    """Self-service requests whose grace period has run out, soonest first."""
    return (
        db.query(ErasureLedgerEntry)
        .filter(_is_open_grace(), ErasureLedgerEntry.scheduled_for <= (now or datetime.now(UTC)))
        .order_by(ErasureLedgerEntry.scheduled_for.asc(), ErasureLedgerEntry.id.asc())
        .limit(limit)
        .all()
    )


def completed_entries(db: Session, *, limit: int) -> list[ErasureLedgerEntry]:
    """Finished entries, newest first — the sweep's resurrection-check population."""
    return (
        db.query(ErasureLedgerEntry)
        .filter(ErasureLedgerEntry.status == "complete")
        .order_by(ErasureLedgerEntry.completed_at.desc().nullslast(), ErasureLedgerEntry.id.desc())
        .limit(limit)
        .all()
    )


def index_check_entries(db: Session, *, limit: int) -> list[ErasureLedgerEntry]:
    """Completed entries for the index-level check, least recently checked first."""
    return (
        db.query(ErasureLedgerEntry)
        .filter(
            ErasureLedgerEntry.status == "complete",
            ErasureLedgerEntry.subject_type.in_(("user", "organization", "org_member")),
        )
        .order_by(
            ErasureLedgerEntry.index_checked_at.asc().nullsfirst(),
            ErasureLedgerEntry.id.asc(),
        )
        .limit(limit)
        .all()
    )


def overdue_entries(db: Session, *, now: datetime | None = None) -> list[ErasureLedgerEntry]:
    """Open entries past their Art. 12(3) one-month deadline.

    The SLA was previously a constant echoed into an API response and measured by
    nothing. This is the measurement. A ``cancelled`` request is not open.
    """
    cutoff = now or datetime.now(UTC)
    return (
        db.query(ErasureLedgerEntry)
        .filter(
            ErasureLedgerEntry.status.notin_(("complete", "cancelled")),
            ErasureLedgerEntry.sla_due_at < cutoff,
        )
        .order_by(ErasureLedgerEntry.sla_due_at.asc())
        .all()
    )
