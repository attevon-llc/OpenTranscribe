"""A takedown link can end as ``removed``: the file was destroyed under an upheld takedown (#1213).

Why
---
An upheld takedown (a legal or rights-holder removal) had no way to end in deletion: the file
stayed quarantined and held for good, or the hold was released and the file went through an
ordinary delete. ``POST /admin/files/{uuid}/remove`` now destroys the file and records that on
the link as ``removed``, so the notice record says what became of each file it named.

What
----
Two CHECK constraints of ``takedown_notice_file`` are rewritten in place (same names, so the model
and the database keep agreeing): the status list gains ``removed``, and the outcome-time rule
(``outcome_at`` is required for a closed or decided link) covers ``removed`` as it does ``upheld``
and ``released``. Both are idempotent (``DROP CONSTRAINT IF EXISTS``, then ``ADD ... NOT VALID`` and
``VALIDATE CONSTRAINT``, which holds only a share-update-exclusive lock while the table is scanned;
it holds one row per file a legal notice named). The value lists are written out here and not read
from the enum: a released revision must not change when the enum grows.

Detection: keyed on the status check's definition containing ``removed``.

Downgrade
---------
Narrows both checks again, and REFUSES while a ``removed`` row exists: narrowing under such a row
would either fail half-way or have to rewrite the legal record to a status it never had, so the
operator keeps the revision (or exports and handles the rows first).

Revision ID: v525_takedown_link_removed
Revises: v524_chat_scope_withdrawn
Create Date: 2026-12-20
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v525_takedown_link_removed"
down_revision = "v524_chat_scope_withdrawn"
branch_labels = None
depends_on = None

#: Module-level so the consistency test can replay the real statements.
UPGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE takedown_notice_file DROP CONSTRAINT IF EXISTS ck_takedown_notice_file_outcome_at;
ALTER TABLE takedown_notice_file DROP CONSTRAINT IF EXISTS ck_takedown_notice_file_status_valid;
ALTER TABLE takedown_notice_file ADD CONSTRAINT ck_takedown_notice_file_status_valid
    CHECK (status IN ('open', 'counter_notice', 'upheld', 'released', 'removed')) NOT VALID;
ALTER TABLE takedown_notice_file ADD CONSTRAINT ck_takedown_notice_file_outcome_at
    CHECK (status NOT IN ('upheld', 'released', 'removed') OR outcome_at IS NOT NULL) NOT VALID;
ALTER TABLE takedown_notice_file VALIDATE CONSTRAINT ck_takedown_notice_file_status_valid;
ALTER TABLE takedown_notice_file VALIDATE CONSTRAINT ck_takedown_notice_file_outcome_at;
"""

DOWNGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM takedown_notice_file WHERE status = 'removed') THEN
        RAISE EXCEPTION
            'refusing to downgrade: takedown_notice_file holds rows with status removed';
    END IF;
END $$;
ALTER TABLE takedown_notice_file DROP CONSTRAINT IF EXISTS ck_takedown_notice_file_outcome_at;
ALTER TABLE takedown_notice_file DROP CONSTRAINT IF EXISTS ck_takedown_notice_file_status_valid;
ALTER TABLE takedown_notice_file ADD CONSTRAINT ck_takedown_notice_file_status_valid
    CHECK (status IN ('open', 'counter_notice', 'upheld', 'released')) NOT VALID;
ALTER TABLE takedown_notice_file ADD CONSTRAINT ck_takedown_notice_file_outcome_at
    CHECK (status NOT IN ('upheld', 'released') OR outcome_at IS NOT NULL) NOT VALID;
ALTER TABLE takedown_notice_file VALIDATE CONSTRAINT ck_takedown_notice_file_status_valid;
ALTER TABLE takedown_notice_file VALIDATE CONSTRAINT ck_takedown_notice_file_outcome_at;
"""


def upgrade() -> None:
    """Allow the ``removed`` link status."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Narrow the checks again, refusing while a ``removed`` row exists."""
    op.execute(DOWNGRADE_SQL)
