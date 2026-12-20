"""One LLM connection per kind of work: ``llm_task_assignment`` (v0.10.0, plan section 7.1).

Why
---
A user had one active LLM connection for everything. Industry practice (Dify's default models,
LibreChat's per-feature models) is a model per kind of work, so a user can run summaries on a
local server and chat on a hosted model. One row per ``(user, task)`` names the connection.

A table rather than more ``user_setting`` keys because the foreign key gives referential
integrity: deleting a connection deletes its assignments and the task falls back to the user's
default, where the ``active_llm_config_id`` setting keeps a pointer that no longer resolves.

Indexes, each named for its query:

* ``uq_llm_task_assignment_user_task (user_id, task)``: the resolver
  (``WHERE user_id = ? AND task = ?``) and the per-user listing (leading column).
* ``ix_llm_task_assignment_config (llm_config_id)``: "which tasks use this connection" and the
  cascade from ``user_llm_settings``, which must not scan the table.

Affected deployments: all. The table starts empty and nothing changes for a user until they
assign a task: every task then resolves exactly as before (the active connection, else the
system provider).

``ck_llm_task_assignment_task`` is created last and is the detection marker. The downgrade drops
the table and every assignment in it; the connections themselves are untouched.

Revision ID: v490_add_llm_task_assignment
Revises: v486_drop_removed_feature_leftovers
Create Date: 2026-12-07
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v490_add_llm_task_assignment"
down_revision = "v486_drop_removed_feature_leftovers"
branch_labels = None
depends_on = None

#: Literal SQL so the migration-safety guard reads all of it. The consistency test compares the
#: CHECK body with ``app.models.llm_task_assignment``.
UPGRADE_SQL = """
CREATE TABLE IF NOT EXISTS llm_task_assignment (
    id SERIAL CONSTRAINT llm_task_assignment_pkey PRIMARY KEY,
    user_id INTEGER NOT NULL CONSTRAINT llm_task_assignment_user_id_fkey REFERENCES "user"(id) ON DELETE CASCADE,
    task VARCHAR(32) NOT NULL,
    llm_config_id INTEGER NOT NULL CONSTRAINT llm_task_assignment_llm_config_id_fkey REFERENCES user_llm_settings(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_llm_task_assignment_user_task UNIQUE (user_id, task)
);
-- Query: "which tasks use this connection", and the ON DELETE CASCADE from user_llm_settings.
CREATE INDEX IF NOT EXISTS ix_llm_task_assignment_config ON llm_task_assignment (llm_config_id);

DO $$ BEGIN
    -- Created last: the detection arm keys on it.
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_llm_task_assignment_task') THEN
        ALTER TABLE llm_task_assignment ADD CONSTRAINT ck_llm_task_assignment_task
            CHECK (task IN ('summary', 'chat', 'speaker_suggestions', 'topics',
                            'redaction_detection'));
    END IF;
END $$;
"""

DOWNGRADE_SQL = """
DROP TABLE IF EXISTS llm_task_assignment;
"""


def upgrade() -> None:
    """Create the table, its index and its CHECK."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Drop the table (every assignment goes; the connections stay)."""
    op.execute(DOWNGRADE_SQL)
