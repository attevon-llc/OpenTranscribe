"""The statements behind the audit outbox relay and spool (v459, issue #1329).

The relay claims due rows with ``FOR UPDATE SKIP LOCKED`` and records outcomes; the spool writes
one row per event on its own connection. Every function takes its session (or, for the spool,
connection) as its first parameter and never commits: the caller owns the short transaction.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import Connection
from sqlalchemy import Row
from sqlalchemy import insert
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.audit_outbox import AuditOutbox

_CLAIM_SQL = """
UPDATE audit_outbox SET next_attempt_at = now() + make_interval(secs => :lease)
WHERE id IN (
    SELECT id FROM audit_outbox
    WHERE status = 'pending' AND next_attempt_at <= now() {only}
    ORDER BY id
    LIMIT :limit
    FOR UPDATE SKIP LOCKED
)
RETURNING id, event_uuid, event_type, payload, attempts, line_written
"""

_STUCK_SQL = """
SELECT count(*) FROM audit_outbox
WHERE status = 'rejected'
   OR (status = 'pending' AND created_at < now() - make_interval(secs => :stuck))
"""

#: One statement for every row that waits a backoff: the arrays are zipped by ``unnest``.
_RETRY_SQL = """
UPDATE audit_outbox AS o
SET attempts = o.attempts + 1, last_error = v.err,
    next_attempt_at = now() + make_interval(secs => v.delay)
FROM unnest(CAST(:ids AS bigint[]), CAST(:delays AS integer[]), CAST(:errors AS text[]))
     AS v(id, delay, err)
WHERE o.id = v.id
"""

#: One statement for every row the sink refused.
_REJECT_SQL = """
UPDATE audit_outbox AS o
SET status = 'rejected', attempts = o.attempts + 1, last_error = v.err
FROM unnest(CAST(:ids AS bigint[]), CAST(:errors AS text[])) AS v(id, err)
WHERE o.id = v.id
"""


def claim_due(
    db: Session, *, only: Sequence[str] | None, lease_seconds: int, limit: int
) -> list[Row[Any]]:
    """Lease up to ``limit`` due pending rows (``next_attempt_at`` pushed forward) and return them.

    ``only`` restricts the claim to those event uuids. Rows are taken ``SKIP LOCKED``, so
    concurrent relays never claim the same row; the caller commits at once.
    """
    sql = _CLAIM_SQL.format(only="AND event_uuid = ANY(CAST(:only AS uuid[]))" if only else "")
    params: dict[str, Any] = {"lease": lease_seconds, "limit": limit}
    if only:
        params["only"] = list(only)
    return list(db.execute(text(sql), params).all())


def mark_sent(db: Session, ids: Sequence[int]) -> None:
    """Mark these rows delivered."""
    db.execute(
        text(
            "UPDATE audit_outbox SET status = 'sent', sent_at = now(), last_error = NULL "
            "WHERE id = ANY(:ids)"
        ),
        {"ids": list(ids)},
    )


def mark_retrying(db: Session, failed: Sequence[tuple[int, int, str]]) -> None:
    """Back off each ``(row id, delay seconds, error)`` and count the attempt."""
    db.execute(
        text(_RETRY_SQL),
        {
            "ids": [row_id for row_id, _, _ in failed],
            "delays": [delay for _, delay, _ in failed],
            "errors": [error for _, _, error in failed],
        },
    )


def mark_rejected(db: Session, rejected: Sequence[tuple[int, str]]) -> None:
    """Mark each ``(row id, error)`` rejected by the sink and count the attempt."""
    db.execute(
        text(_REJECT_SQL),
        {"ids": [row_id for row_id, _ in rejected], "errors": [error for _, error in rejected]},
    )


def count_stuck(db: Session, stuck_seconds: int) -> int:
    """Rows rejected, or pending longer than ``stuck_seconds``."""
    return int(db.execute(text(_STUCK_SQL), {"stuck": stuck_seconds}).scalar() or 0)


def delete_sent_before(db: Session, keep_days: int) -> int:
    """Delete ``sent`` rows older than ``keep_days``; the number removed. The caller commits."""
    result = db.execute(
        text(
            "DELETE FROM audit_outbox WHERE status = 'sent' "
            "AND sent_at < now() - make_interval(days => :d)"
        ),
        {"d": int(keep_days)},
    )
    return int(getattr(result, "rowcount", 0) or 0)


def insert_event(connection: Connection, values: dict[str, Any]) -> None:
    """Write one outbox row on ``connection`` (the spool's own pool)."""
    connection.execute(insert(AuditOutbox).values(**values))
