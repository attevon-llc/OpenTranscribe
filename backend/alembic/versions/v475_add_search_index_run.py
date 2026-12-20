"""Add the durable run record of search-index rebuilds (issue #1232 Lane A, owner decision D7).

Why
---
A chunk-index rebuild (copy the corpus into a new versioned index, catch up, verify, swap, keep
the previous index for a rollback window) spans hours and many Celery messages. Its record lived
only in Redis, so a Redis restart lost both the history and the facts a resumed run needs (which
index is being built, from which, in which vector space). Phase 2 (the search
phase 2 design notes) builds tenant model moves on the same record (``kind``).
Redis keeps only the live lease and the per-run dirty set.

What it does
------------
Creates ``search_index_run``: integer key inside, ``uuid`` outside; ``kind`` and ``state`` are
CHECKed sets; ``spec`` is the target ``EmbeddingSpec`` as a JSON object. Indexes, each named for
its query:

* ``uq_search_index_run_uuid``: one run by public id (status, cancel, rollback, finish);
* ``uq_search_index_run_one_active``: at most ONE run building, swapping or inside its rollback
  window, enforced by the database (the start's INSERT is the claim);
* ``ix_search_index_run_created``: the history, newest first, keyset-paged;
* ``ix_search_index_run_triggered_by``: the ``ON DELETE SET NULL`` lookup on ``user``.

Affected deployments: all. No row exists until an admin starts a rebuild or switches the
embedding model.

Detection marker: ``ck_search_index_run_state`` (created with the table, its last CHECK).

Downgrade drops the table: the indices and aliases it describes are untouched, and the record
is history, not state any other table references.

Revision ID: v475_add_search_index_run
Revises: v474_add_chat_message_source
Create Date: 2026-12-05
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v475_add_search_index_run"
down_revision = "v474_add_chat_message_source"
branch_labels = None
depends_on = None

# Literal SQL so the migration-safety guard reads all of it. The CHECK bodies are frozen copies
# of ``app.models.search_index_run``; the consistency test compares them.
UPGRADE_SQL = """
CREATE TABLE IF NOT EXISTS search_index_run (
    id BIGINT GENERATED ALWAYS AS IDENTITY CONSTRAINT search_index_run_pkey PRIMARY KEY,
    uuid UUID NOT NULL,
    kind VARCHAR(32) NOT NULL DEFAULT 'rebuild',
    state VARCHAR(32) NOT NULL,
    source_index VARCHAR(255) NOT NULL,
    target_index VARCHAR(255) NOT NULL,
    model_name VARCHAR(255) NOT NULL,
    previous_model_name VARCHAR(255) NOT NULL,
    spec JSONB NOT NULL,
    ml_model_id VARCHAR(255),
    previous_ml_model_id VARCHAR(255),
    build_pipeline VARCHAR(255),
    triggered_by INTEGER CONSTRAINT search_index_run_triggered_by_fkey REFERENCES "user"(id) ON DELETE SET NULL,
    total_batches INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    swapped_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    CONSTRAINT ck_search_index_run_kind CHECK (kind IN ('rebuild', 'copy', 'tenant_move')),
    CONSTRAINT ck_search_index_run_spec CHECK (jsonb_typeof(spec) = 'object'),
    CONSTRAINT ck_search_index_run_batches CHECK (total_batches >= 0),
    CONSTRAINT ck_search_index_run_state CHECK (state IN ('building', 'swapping', 'swapped',
        'failed', 'cancelled', 'rolled_back', 'retired'))
);

-- Query: one run by public id (GET/POST /search/rebuild*, the Celery steps).
CREATE UNIQUE INDEX IF NOT EXISTS uq_search_index_run_uuid ON search_index_run (uuid);
-- Query: the active run; also the one-at-a-time claim (a second INSERT violates it).
CREATE UNIQUE INDEX IF NOT EXISTS uq_search_index_run_one_active ON search_index_run ((true))
    WHERE state IN ('building', 'swapping', 'swapped');
-- Query: the run history, newest first, keyset by (created_at, id).
CREATE INDEX IF NOT EXISTS ix_search_index_run_created
    ON search_index_run (created_at DESC, id DESC);
-- Query: the ON DELETE SET NULL lookup when a user row is deleted.
CREATE INDEX IF NOT EXISTS ix_search_index_run_triggered_by
    ON search_index_run (triggered_by) WHERE triggered_by IS NOT NULL;
"""

DOWNGRADE_SQL = """
DROP TABLE IF EXISTS search_index_run;
"""


def upgrade() -> None:
    """Apply this revision."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Revert this revision."""
    op.execute(DOWNGRADE_SQL)
