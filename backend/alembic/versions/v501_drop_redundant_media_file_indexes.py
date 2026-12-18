"""Drop two ``media_file`` indexes that another index already covers.

Why
---
* ``idx_media_file_uuid`` (v010, plain B-tree on ``uuid``) duplicates ``media_file_uuid_key``,
  the B-tree the column's UNIQUE constraint owns: same column, same order, no predicate. Every
  lookup by uuid is served by either, so the planner picks one by a coin toss of equal costs
  while every insert and every uuid-changing update maintains both.
* ``ix_media_file_is_quarantined`` (v370, ``(is_quarantined) WHERE is_quarantined = true``) is
  covered by the partial takedown review indexes (``app/db/list_indexes.py``:
  ``ix_media_file_takedown_review`` and ``ix_media_file_org_takedown_review``, both
  ``WHERE is_quarantined OR legal_hold``). A query that filters on ``is_quarantined`` implies
  their predicate (PostgreSQL 17, "Partial Indexes"), so they serve it, and they also yield the
  review order and, for an organization, its tenant in the index condition. While the narrower
  index existed the planner read it instead: every takedown on the platform, filtered to one
  organization afterwards, then sorted (``tests/unit/files/test_admin_file_query_plans.py``).

Nothing depends on either index (``pg_depend`` holds no entry for them; no constraint uses
them, and no foreign key references ``media_file.uuid`` through the plain one).

What
----
``DROP INDEX IF EXISTS`` for both, idempotent, under a 30 s ``lock_timeout``: dropping an index
takes a brief ACCESS EXCLUSIVE lock on ``media_file`` and rewrites nothing. No data changes.

Detection: the revision leaves nothing behind to key on, so the startup runner's arm keys on the
ABSENCE of both indexes (the v486 shape).

Downgrade
---------
Re-creates both indexes as they were.

Revision ID: v501_drop_redundant_media_file_indexes
Revises: v500_add_pg_trgm_extension
Create Date: 2026-12-13
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v501_drop_redundant_media_file_indexes"
down_revision = "v500_add_pg_trgm_extension"
branch_labels = None
depends_on = None

#: The indexes this revision drops (the detection probe names the same two).
DROPPED_INDEXES = ("idx_media_file_uuid", "ix_media_file_is_quarantined")

#: Module-level so the consistency test can replay the real statements.
UPGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
DROP INDEX IF EXISTS idx_media_file_uuid;
DROP INDEX IF EXISTS ix_media_file_is_quarantined;
"""

DOWNGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
CREATE INDEX IF NOT EXISTS idx_media_file_uuid ON media_file (uuid);
CREATE INDEX IF NOT EXISTS ix_media_file_is_quarantined
    ON media_file (is_quarantined) WHERE is_quarantined = true;
"""


def upgrade() -> None:
    """Drop both redundant indexes."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Re-create both indexes."""
    op.execute(DOWNGRADE_SQL)
