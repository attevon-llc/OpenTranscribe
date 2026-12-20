"""A takedown link can end as ``removed``: the file was destroyed under an upheld takedown (#1213).

Why
---
An upheld takedown (a legal or rights-holder removal) had no way to end in deletion: the file
stayed quarantined and held for good, or the hold was released and the file went through an
ordinary delete. ``POST /admin/files/{uuid}/remove`` now destroys the file and records that on
the link as ``removed``, so the notice record says what became of each file it named.

What
----
``removed_at TIMESTAMPTZ`` (nullable, no default: a metadata-only change) records when a removal
closed the link, so the upheld decision's own ``outcome_at`` and ``outcome_note`` (counsel's record)
are kept and not overwritten. Two CHECK constraints of ``takedown_notice_file`` are rewritten in
place (same names, so the model and the database keep agreeing): the status list gains ``removed``,
and the outcome-time rule (``outcome_at`` is required for a closed or decided link) covers
``removed`` as it does ``upheld`` and ``released``. Both are idempotent (``ADD COLUMN IF NOT
EXISTS``, ``DROP CONSTRAINT IF EXISTS`` then ``ADD``). The new checks are added ``NOT VALID`` and then
validated because the migration-safety guard requires that shape; in one transaction it buys no
lock relief (the ``ADD`` still takes its lock until the commit), and the table needs none: it holds
one row per file a legal notice named. The value lists are written out here and not read from the
enum: a released revision must not change when the enum grows. The audit guard trigger of the table (v453) lists the columns the application may
update, so both of its triggers are recreated with ``removed_at`` added (and without it on downgrade).

Detection: keyed on the status check's definition containing ``removed``.

Downgrade
---------
Narrows both checks again, drops ``removed_at``, and REFUSES while a ``removed`` row exists: narrowing under such a row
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

#: The guard's mutable-column list of ``takedown_notice_file``: v453's, and v525's with ``removed_at``.
#: The trigger statements below spell the same lists out (a literal: the migration-safety guard reads
#: built SQL as a risk). Frozen here; ``tests/unit/db/test_audit_protection_registry.py`` pins the live trigger to the registry.
NULLS = "{file_id,organization_id}"
MUTABLE_V453 = "{status,counter_notice_received_at,outcome_at,outcome_note,legal_hold_placed}"
MUTABLE_V525 = (
    "{status,counter_notice_received_at,outcome_at,outcome_note,removed_at,legal_hold_placed}"
)


#: Module-level so the consistency test can replay the real statements.
UPGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE takedown_notice_file ADD COLUMN IF NOT EXISTS removed_at TIMESTAMPTZ;
ALTER TABLE takedown_notice_file DROP CONSTRAINT IF EXISTS ck_takedown_notice_file_outcome_at;
ALTER TABLE takedown_notice_file DROP CONSTRAINT IF EXISTS ck_takedown_notice_file_status_valid;
ALTER TABLE takedown_notice_file ADD CONSTRAINT ck_takedown_notice_file_status_valid
    CHECK (status IN ('open', 'counter_notice', 'upheld', 'released', 'removed')) NOT VALID;
ALTER TABLE takedown_notice_file ADD CONSTRAINT ck_takedown_notice_file_outcome_at
    CHECK (status NOT IN ('upheld', 'released', 'removed') OR outcome_at IS NOT NULL) NOT VALID;
ALTER TABLE takedown_notice_file VALIDATE CONSTRAINT ck_takedown_notice_file_status_valid;
ALTER TABLE takedown_notice_file VALIDATE CONSTRAINT ck_takedown_notice_file_outcome_at;
DROP TRIGGER IF EXISTS trg_audit_guard_truncate_takedown_notice_file ON takedown_notice_file;
CREATE TRIGGER trg_audit_guard_truncate_takedown_notice_file BEFORE TRUNCATE ON takedown_notice_file
  FOR EACH STATEMENT EXECUTE FUNCTION audit_row_guard('{status,counter_notice_received_at,outcome_at,outcome_note,removed_at,legal_hold_placed}', '{file_id,organization_id}');
DROP TRIGGER IF EXISTS trg_audit_guard_takedown_notice_file ON takedown_notice_file;
CREATE TRIGGER trg_audit_guard_takedown_notice_file BEFORE UPDATE OR DELETE ON takedown_notice_file
  FOR EACH ROW EXECUTE FUNCTION audit_row_guard('{status,counter_notice_received_at,outcome_at,outcome_note,removed_at,legal_hold_placed}', '{file_id,organization_id}');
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
ALTER TABLE takedown_notice_file DROP COLUMN IF EXISTS removed_at;
ALTER TABLE takedown_notice_file DROP CONSTRAINT IF EXISTS ck_takedown_notice_file_outcome_at;
ALTER TABLE takedown_notice_file DROP CONSTRAINT IF EXISTS ck_takedown_notice_file_status_valid;
ALTER TABLE takedown_notice_file ADD CONSTRAINT ck_takedown_notice_file_status_valid
    CHECK (status IN ('open', 'counter_notice', 'upheld', 'released')) NOT VALID;
ALTER TABLE takedown_notice_file ADD CONSTRAINT ck_takedown_notice_file_outcome_at
    CHECK (status NOT IN ('upheld', 'released') OR outcome_at IS NOT NULL) NOT VALID;
ALTER TABLE takedown_notice_file VALIDATE CONSTRAINT ck_takedown_notice_file_status_valid;
ALTER TABLE takedown_notice_file VALIDATE CONSTRAINT ck_takedown_notice_file_outcome_at;
DROP TRIGGER IF EXISTS trg_audit_guard_truncate_takedown_notice_file ON takedown_notice_file;
CREATE TRIGGER trg_audit_guard_truncate_takedown_notice_file BEFORE TRUNCATE ON takedown_notice_file
  FOR EACH STATEMENT EXECUTE FUNCTION audit_row_guard('{status,counter_notice_received_at,outcome_at,outcome_note,legal_hold_placed}', '{file_id,organization_id}');
DROP TRIGGER IF EXISTS trg_audit_guard_takedown_notice_file ON takedown_notice_file;
CREATE TRIGGER trg_audit_guard_takedown_notice_file BEFORE UPDATE OR DELETE ON takedown_notice_file
  FOR EACH ROW EXECUTE FUNCTION audit_row_guard('{status,counter_notice_received_at,outcome_at,outcome_note,legal_hold_placed}', '{file_id,organization_id}');
"""


def upgrade() -> None:
    """Allow the ``removed`` link status."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Narrow the checks again, refusing while a ``removed`` row exists."""
    op.execute(DOWNGRADE_SQL)
