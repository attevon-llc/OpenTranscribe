"""Drop ``ix_model_licence_acceptance_recent``: the admin list it was built for does not exist.

Why
---
v481 created the index for "the admin list, newest first, keyset-paged on (accepted_at, id)".
That list was never wired to a route: its only statement, ``licence_acceptance_queries.page``,
had no production caller and was deleted with the other dead code in c88df43667. The three
statements left on the table (``app/services/local_models/licence_acceptance_queries.py``:
``insert_if_new``, ``is_accepted``, ``accepted_versions``) are served by
``ix_model_licence_acceptance_model_version`` and the ``line_sha256`` unique index, and their plans
are the same with and without this index, natural and with ``enable_seqscan = off``
(``tests/unit/local_models/test_model_licence_acceptance_query_plans.py``, measured on 20,000 rows before this
revision). Every import of the engine's acceptance file still paid to maintain it.

Nothing depends on the index: no constraint owns it and ``pg_depend`` holds no entry for it.

What
----
``DROP INDEX IF EXISTS``, idempotent, under a 30 s ``lock_timeout``: dropping an index takes a
brief ACCESS EXCLUSIVE lock on a small table and rewrites nothing. No data changes.

Detection: the revision leaves nothing behind to key on, so the startup runner's arm keys on the
ABSENCE of the index (the v501 shape).

Downgrade
---------
Re-creates the index exactly as v481 did.

Revision ID: v505_drop_model_licence_acceptance_recent_index
Revises: v503_settings_registry
Create Date: 2026-12-18
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v505_drop_model_licence_acceptance_recent_index"
down_revision = "v503_settings_registry"
branch_labels = None
depends_on = None

#: The index this revision drops (the detection probe names the same one).
DROPPED_INDEX = "ix_model_licence_acceptance_recent"

#: Module-level so the consistency test can replay the real statements.
UPGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
DROP INDEX IF EXISTS ix_model_licence_acceptance_recent;
"""

DOWNGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
CREATE INDEX IF NOT EXISTS ix_model_licence_acceptance_recent
    ON model_licence_acceptance (accepted_at DESC, id DESC);
"""


def upgrade() -> None:
    """Drop the unused index."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Re-create the index."""
    op.execute(DOWNGRADE_SQL)
