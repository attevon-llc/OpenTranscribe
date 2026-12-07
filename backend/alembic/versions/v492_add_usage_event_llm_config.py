"""Which LLM connection served a usage event: ``usage_event.llm_config_id`` (v0.10.0, plan 7.3).

Why
---
A connection card shows tokens over the last 30 days and an estimated cost. ``usage_event``
recorded provider and model in its JSON metadata but not the connection, so two connections to
the same model could not be told apart. The new column holds the connection's integer key, set
by the service factories (NULL for the system provider, for events that are not LLM calls, and
once the connection is deleted: ``ON DELETE SET NULL`` keeps the usage record).

``usage_event`` is a large table. A nullable column with no default is catalog-only in
PostgreSQL, and the foreign key is added ``NOT VALID`` then validated (validation takes only a
``SHARE UPDATE EXCLUSIVE`` lock, which does not block writes), under a 30 s ``lock_timeout``.

THIS REVISION BUILDS NO INDEX ITSELF. ``ix_usage_event_llm_config_time (llm_config_id,
created_at) WHERE llm_config_id IS NOT NULL`` serves the per-connection 30-day totals and the
``ON DELETE SET NULL`` lookup. ``CREATE INDEX CONCURRENTLY`` waits for every transaction that can
still see the table, so the runner builds it after the upgrade (``app/db/llm_usage_indexes.py``
through ``app.db.concurrent_indexes``, retried on every start until it exists), the way v463's
trash index and v480's live-file index are built. No detection rung requires it.

``fk_usage_event_llm_config`` is created last and is the detection marker. The downgrade drops
the index, the constraint and the column, and so discards which connection each event used.

Revision ID: v492_add_usage_event_llm_config
Revises: v491_add_llm_connection_health
Create Date: 2026-12-07
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v492_add_usage_event_llm_config"
down_revision = "v491_add_llm_connection_health"
branch_labels = None
depends_on = None

UPGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE usage_event ADD COLUMN IF NOT EXISTS llm_config_id INTEGER NULL;
DO $$ BEGIN
    -- Created last: the detection arm keys on it.
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_usage_event_llm_config') THEN
        ALTER TABLE usage_event ADD CONSTRAINT fk_usage_event_llm_config
            FOREIGN KEY (llm_config_id) REFERENCES user_llm_settings(id)
            ON DELETE SET NULL NOT VALID;
    END IF;
END $$;
ALTER TABLE usage_event VALIDATE CONSTRAINT fk_usage_event_llm_config;
"""

DOWNGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
DROP INDEX IF EXISTS ix_usage_event_llm_config_time;
ALTER TABLE usage_event DROP CONSTRAINT IF EXISTS fk_usage_event_llm_config;
ALTER TABLE usage_event DROP COLUMN IF EXISTS llm_config_id;
"""


def upgrade() -> None:
    """Add the column and its foreign key; the index is built after the upgrade."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Drop the index, the constraint and the column."""
    op.execute(DOWNGRADE_SQL)
