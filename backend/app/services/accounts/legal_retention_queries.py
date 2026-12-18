"""The statement of the legal-acceptance retention sweep: the repository layer.

The database refuses a DELETE on ``legal_acceptance`` unless the transaction has set
``opentranscribe.legal_retention_sweep = 'on'`` and the row's ``retain_until`` has passed.
Nothing here commits; the caller keeps its transaction.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

#: Ordered oldest-due first so a backlog drains in deadline order.
_DELETE_DUE_SQL = text(
    """
    DELETE FROM legal_acceptance WHERE id IN (
        SELECT id FROM legal_acceptance
         WHERE retain_until IS NOT NULL AND retain_until <= now()
         ORDER BY retain_until, id
         LIMIT :limit
    )
    """
)


def delete_due_acceptances(db: Session, limit: int) -> int:
    """Delete up to ``limit`` records past ``retain_until`` in the caller's transaction.

    ``SET LOCAL`` scopes the sweep flag to this transaction, so it cannot leak to other work on
    a pooled connection. Returns the number deleted; the caller commits.
    """
    db.execute(text("SET LOCAL opentranscribe.legal_retention_sweep = 'on'"))
    result = db.execute(_DELETE_DUE_SQL, {"limit": int(limit)})
    return int(getattr(result, "rowcount", 0) or 0)
