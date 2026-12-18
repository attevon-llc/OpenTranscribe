"""Let a tenant move's rollback window run beside other work (issue #978 phase 2, lane SM-C).

Why
---
``search_index_run`` (v475) admits ONE active run, and a run stays active through its rollback
window (``swapped``). That is right for a rebuild, which swaps the whole index. A tenant move
(the search phase 2 design notes) keeps the tenant's old copy for
``SEARCH_INDEX_ROLLBACK_RETENTION_HOURS`` (168 by default); if that held the slot, one
organization's move would stop every other tenant from moving, and the index from being rebuilt,
for a week. So the window of a tenant move is per tenant instead.

What it does
------------
* ``uq_search_index_run_one_active`` is rebuilt with a narrower predicate: ``building``,
  ``swapping`` and the new ``rolling_back`` hold the slot for every kind, and ``swapped`` holds it
  only for ``rebuild`` and ``copy``. A move being built, flipped or rolled back still excludes a
  rebuild, which is what keeps a rebuild from swapping the index under it.
* ``ck_search_index_run_state`` gains ``rolling_back`` (a move being returned to its source).
* ``uq_search_index_run_open_move_org`` / ``_personal``: at most one move per tenant that has not
  ended (the personal scope is ``organization_id`` NULL, the same two-index shape as
  ``search_tenant_space``).
* ``ix_search_index_run_tenant_created``: a tenant's run history, keyset-paged on
  ``(created_at, id)``; ``ix_search_index_run_swapped_moves``: the moves inside their window
  (the retention tick and "is a space still holding a retained copy").
* ``ck_search_index_run_move_source``: a move names its source space as well as its target.

The table holds one row per rebuild or move, so the indexes are built in the transaction under
a 30 s ``lock_timeout`` (the precedent is v464: the unique index must replace the old one in one
step, or nothing enforces one active run in between). Every statement is idempotent.

Affected deployments: all. Community edition has no tenant moves; its rebuilds behave as before.

Detection marker: ``ck_search_index_run_move_source``, the last constraint created.

Downgrade restores the v475 slot rule and state list. It first ends any open tenant move
(``failed``), because a run in ``rolling_back`` would violate the old CHECK and an open move
would violate the old slot rule; the indices and aliases it describes are untouched.

Revision ID: v477_add_search_tenant_move_runs
Revises: v476_add_search_embedding_spaces
Create Date: 2026-12-05
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v477_add_search_tenant_move_runs"
down_revision = "v476_add_search_embedding_spaces"
branch_labels = None
depends_on = None

# Literal SQL so the migration-safety guard reads all of it. The predicates and CHECK bodies are
# frozen copies of ``app.models.search_index_run``; the consistency test compares them.
UPGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE search_index_run DROP CONSTRAINT IF EXISTS ck_search_index_run_state;
ALTER TABLE search_index_run ADD CONSTRAINT ck_search_index_run_state
    CHECK (state IN ('building', 'swapping', 'swapped', 'rolling_back', 'failed', 'cancelled',
        'rolled_back', 'retired')) NOT VALID;
ALTER TABLE search_index_run VALIDATE CONSTRAINT ck_search_index_run_state;

-- Query: the run that holds the slot (``active_run``) and the one-active rule.
DROP INDEX IF EXISTS uq_search_index_run_one_active;
CREATE UNIQUE INDEX uq_search_index_run_one_active ON search_index_run ((true))
    WHERE state IN ('building', 'swapping', 'rolling_back')
        OR (state = 'swapped' AND kind <> 'tenant_move');
-- Query: a tenant's open move; also the one-open-move-per-tenant rule.
CREATE UNIQUE INDEX IF NOT EXISTS uq_search_index_run_open_move_org
    ON search_index_run (organization_id)
    WHERE kind = 'tenant_move' AND state IN ('building', 'swapping', 'rolling_back', 'swapped')
        AND organization_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_search_index_run_open_move_personal
    ON search_index_run ((organization_id IS NULL))
    WHERE kind = 'tenant_move' AND state IN ('building', 'swapping', 'rolling_back', 'swapped')
        AND organization_id IS NULL;
-- Query: a tenant's run history, newest first.
CREATE INDEX IF NOT EXISTS ix_search_index_run_tenant_created
    ON search_index_run (organization_id, created_at DESC, id DESC)
    WHERE kind = 'tenant_move';
-- Query: the moves inside their rollback window, oldest first.
CREATE INDEX IF NOT EXISTS ix_search_index_run_swapped_moves
    ON search_index_run (swapped_at)
    WHERE kind = 'tenant_move' AND state = 'swapped';

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'ck_search_index_run_move_source'
                     AND conrelid = 'search_index_run'::regclass) THEN
        ALTER TABLE search_index_run ADD CONSTRAINT ck_search_index_run_move_source
            CHECK (kind <> 'tenant_move' OR source_space_id IS NOT NULL) NOT VALID;
    END IF;
END $$;
ALTER TABLE search_index_run VALIDATE CONSTRAINT ck_search_index_run_move_source;
"""

DOWNGRADE_SQL = """
UPDATE search_index_run SET state = 'failed', finished_at = COALESCE(finished_at, now())
    WHERE kind = 'tenant_move' AND state IN ('building', 'swapping', 'rolling_back', 'swapped');
ALTER TABLE search_index_run DROP CONSTRAINT IF EXISTS ck_search_index_run_move_source;
DROP INDEX IF EXISTS ix_search_index_run_swapped_moves;
DROP INDEX IF EXISTS ix_search_index_run_tenant_created;
DROP INDEX IF EXISTS uq_search_index_run_open_move_personal;
DROP INDEX IF EXISTS uq_search_index_run_open_move_org;
DROP INDEX IF EXISTS uq_search_index_run_one_active;
CREATE UNIQUE INDEX IF NOT EXISTS uq_search_index_run_one_active ON search_index_run ((true))
    WHERE state IN ('building', 'swapping', 'swapped');
ALTER TABLE search_index_run DROP CONSTRAINT IF EXISTS ck_search_index_run_state;
ALTER TABLE search_index_run ADD CONSTRAINT ck_search_index_run_state
    CHECK (state IN ('building', 'swapping', 'swapped', 'failed', 'cancelled', 'rolled_back',
        'retired')) NOT VALID;
ALTER TABLE search_index_run VALIDATE CONSTRAINT ck_search_index_run_state;
"""


def upgrade() -> None:
    """Apply this revision."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Revert this revision."""
    op.execute(DOWNGRADE_SQL)
