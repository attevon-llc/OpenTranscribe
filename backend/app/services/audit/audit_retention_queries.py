"""The statement of the audit retention sweep: the repository layer.

``audit_prune`` is the only way the application role can delete an audit row: it refuses any
table outside its hardcoded list and clamps the age to the floor itself. Nothing here commits.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.audit_protection import prunable_tables


def prune_audit_tables(db: Session, keep_days: int) -> dict[str, int]:
    """Prune every prunable table older than ``keep_days`` in the caller's transaction.

    Returns the number of rows removed per table. ``keep_days`` below the floor is clamped by
    the SQL function, not trusted here.
    """
    names = [table.name for table in prunable_tables()]
    rows = db.execute(
        text(
            "SELECT n, audit_prune(CAST('public.' || n AS regclass), :d) "
            "FROM unnest(CAST(:names AS text[])) AS n"
        ),
        {"names": names, "d": int(keep_days)},
    ).all()
    return {str(name): int(removed or 0) for name, removed in rows}
