"""Whether an AI connection may be used at all: ``user_llm_settings.is_enabled`` (v0.10.0, plan 9.3).

Why
---
``user_llm_settings.is_active`` is the exclusive "default connection" mirror (issue #607), not an
enabled flag, so a connection could only be kept or deleted. A user who wants to pause one (a key
being rotated, a provider that is down, a model not to be used for now) needs to switch it off
without losing its settings. ``is_enabled`` is that switch: a disabled connection is skipped by
the per-task resolver and cannot be the default.

The column is ``NOT NULL DEFAULT true``, so every existing connection stays enabled. A constant
default is catalog-only in PostgreSQL 11 and later (no table rewrite), under a 30 s
``lock_timeout``. The table is one row per connection per user, so there is no query that needs
an index on it: connections are read by primary key, by ``uuid`` or by ``user_id``, all of which
already have one.

The column itself is the detection marker (``cat.has_column``). The downgrade drops it, which
makes every connection usable again.

Revision ID: v495_add_llm_connection_is_enabled
Revises: v494_add_media_file_source_kind
Create Date: 2026-12-07
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v495_add_llm_connection_is_enabled"
down_revision = "v494_add_media_file_source_kind"
branch_labels = None
depends_on = None

#: Module-level so the consistency test can replay the real statements.
UPGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE user_llm_settings
    ADD COLUMN IF NOT EXISTS is_enabled BOOLEAN NOT NULL DEFAULT true;
"""

DOWNGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE user_llm_settings DROP COLUMN IF EXISTS is_enabled;
"""


def upgrade() -> None:
    """Add the column; every existing connection stays enabled."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Drop the column, so every connection is usable again."""
    op.execute(DOWNGRADE_SQL)
