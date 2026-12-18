"""Two partial indexes for the reconciliation sweep's reads of finished erasure-ledger rows.

Why
---
``ledger_queries.completed_entries`` (the sweep's resurrection-check population, newest finished
first) and ``index_check_entries`` (completed entries for the index-level check, least recently
checked first) read the ``complete`` rows. On a healthy deployment nearly every row is
``complete``, and the existing partial indexes cover only the open ones (``status <> 'complete'``),
so both reads sequentially scanned and sorted the whole ledger on every sweep tick. Forced with
``enable_seqscan = off`` the plan was still a sequential scan: no index could serve them.

What
----
* ``ix_erasure_ledger_completed`` on ``(completed_at DESC NULLS LAST, id DESC)`` where
  ``status = 'complete'``: the order of ``completed_entries``, so ``LIMIT n`` reads n index entries.
* ``ix_erasure_ledger_index_check`` on ``(index_checked_at ASC NULLS FIRST, id ASC)`` where
  ``status = 'complete'`` and ``subject_type`` is one of ``user``, ``organization``, ``org_member``:
  the filter and order of ``index_check_entries``.

``CREATE INDEX IF NOT EXISTS`` under a 30 s ``lock_timeout``, idempotent. Nothing but the index
build is written; the table is small next to the files and speakers the sweep protects.

Detection: both index names (the last revision to create them wins; either missing means not yet).

Downgrade
---------
Drops both indexes.

Revision ID: v523_erasure_ledger_complete_indexes
Revises: v505_drop_model_licence_acceptance_recent_index
Create Date: 2026-12-18
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v523_erasure_ledger_complete_indexes"
down_revision = "v505_drop_model_licence_acceptance_recent_index"
branch_labels = None
depends_on = None

UPGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
CREATE INDEX IF NOT EXISTS ix_erasure_ledger_completed
    ON erasure_ledger (completed_at DESC NULLS LAST, id DESC)
    WHERE status = 'complete';
CREATE INDEX IF NOT EXISTS ix_erasure_ledger_index_check
    ON erasure_ledger (index_checked_at ASC NULLS FIRST, id ASC)
    WHERE status = 'complete' AND subject_type IN ('user', 'organization', 'org_member');
"""

DOWNGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
DROP INDEX IF EXISTS ix_erasure_ledger_index_check;
DROP INDEX IF EXISTS ix_erasure_ledger_completed;
"""


def upgrade() -> None:
    """Create both indexes."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Drop both indexes."""
    op.execute(DOWNGRADE_SQL)
