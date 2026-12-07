"""Runtime health and non-secret provider options on an LLM connection (v0.10.0, plan 7.2, 5.2).

Why
---
``user_llm_settings`` records only the result of the explicit "Test connection". Whether a
connection actually works is learned from real traffic, so four nullable columns are added:

* ``last_used_at``: the last time a feature call went through the connection (written at most
  once a minute per connection, a conditional UPDATE, so a chat stream does not write per token).
* ``last_error_at`` and ``last_error_code``: the last failed call and its class. The code comes
  from a CLOSED set (``ck_user_llm_settings_last_error_code``), never provider text, which can
  echo the prompt.
* ``provider_options JSONB``: non-secret provider settings that have no column of their own
  (Vertex AI: project id and region, plan section 5.2), so no provider-specific column ever
  lands on the table. Secrets stay in the encrypted ``api_key`` column.

All four are nullable with no default, so adding them rewrites nothing. Every query that reads
them is by primary key or the existing ``ix_user_llm_settings_user_provider (user_id, provider)``
list, so no index is added. The two CHECKs are added ``NOT VALID`` and then validated (the table
is one row per connection, but the rule is the same everywhere).

``ck_user_llm_settings_provider_options`` is created last and is the detection marker. The
downgrade drops the columns and so DISCARDS the recorded health and every stored option.

Revision ID: v491_add_llm_connection_health
Revises: v490_add_llm_task_assignment
Create Date: 2026-12-07
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v491_add_llm_connection_health"
down_revision = "v490_add_llm_task_assignment"
branch_labels = None
depends_on = None

UPGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE user_llm_settings ADD COLUMN IF NOT EXISTS last_used_at TIMESTAMPTZ NULL;
ALTER TABLE user_llm_settings ADD COLUMN IF NOT EXISTS last_error_at TIMESTAMPTZ NULL;
ALTER TABLE user_llm_settings ADD COLUMN IF NOT EXISTS last_error_code VARCHAR(64) NULL;
ALTER TABLE user_llm_settings ADD COLUMN IF NOT EXISTS provider_options JSONB NULL;
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'ck_user_llm_settings_last_error_code'
    ) THEN
        ALTER TABLE user_llm_settings ADD CONSTRAINT ck_user_llm_settings_last_error_code
            CHECK (last_error_code IS NULL OR last_error_code IN (
                'auth_failed', 'rate_limited', 'model_not_found', 'quota_exceeded', 'timeout',
                'provider_error', 'budget_refused', 'egress_refused')) NOT VALID;
    END IF;
    -- Created last: the detection arm keys on it.
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'ck_user_llm_settings_provider_options'
    ) THEN
        ALTER TABLE user_llm_settings ADD CONSTRAINT ck_user_llm_settings_provider_options
            CHECK (provider_options IS NULL
                   OR jsonb_typeof(provider_options) = 'object') NOT VALID;
    END IF;
END $$;
ALTER TABLE user_llm_settings VALIDATE CONSTRAINT ck_user_llm_settings_last_error_code;
ALTER TABLE user_llm_settings VALIDATE CONSTRAINT ck_user_llm_settings_provider_options;
"""

DOWNGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE user_llm_settings DROP CONSTRAINT IF EXISTS ck_user_llm_settings_provider_options;
ALTER TABLE user_llm_settings DROP CONSTRAINT IF EXISTS ck_user_llm_settings_last_error_code;
ALTER TABLE user_llm_settings DROP COLUMN IF EXISTS provider_options;
ALTER TABLE user_llm_settings DROP COLUMN IF EXISTS last_error_code;
ALTER TABLE user_llm_settings DROP COLUMN IF EXISTS last_error_at;
ALTER TABLE user_llm_settings DROP COLUMN IF EXISTS last_used_at;
"""


def upgrade() -> None:
    """Add the columns and the two CHECKs."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Drop the CHECKs and the columns (recorded health and options are discarded)."""
    op.execute(DOWNGRADE_SQL)
