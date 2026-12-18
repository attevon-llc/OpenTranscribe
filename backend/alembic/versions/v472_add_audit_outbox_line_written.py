"""Record on each outbox row whether its audit line is already written (audit M8).

Why
---
Every audit event now reaches the sink through ``audit_outbox`` (see
``docs/design/audit_indexing_outbox_plan.md``). Two kinds of row exist. A governance row is staged
in the change's own transaction, so its audit line must not be written until the change has
committed: the relay writes it once it has delivered the row. An outcome row (``log()``: a failed
sign-in, a refusal, an administrative action) is committed on its own and its line is written at
once, when the event happens; the relay must not write it a second time. The relay needs one bit
to tell them apart.

That bit is delivery state, like ``status``, ``attempts`` and ``sent_at``, so it is a typed column
and not a key inside ``payload``, which stays exactly the document the sink receives.

``line_written BOOLEAN NOT NULL DEFAULT false``: an existing row (a v459 governance row) reads
false, which is correct (its line is still the relay's to write). Adding a column with a constant
default is a catalogue-only change in PostgreSQL 11 and later, no rewrite.

Detection marker: ``audit_outbox.line_written``.

The downgrade drops the column. A pending outcome row would then have its line written a second
time when it is delivered; drain the relay first.

Revision ID: v472_add_audit_outbox_line_written
Revises: v471_add_owner_since
Create Date: 2026-11-27
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v472_add_audit_outbox_line_written"
down_revision = "v471_add_owner_since"
branch_labels = None
depends_on = None

UPGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE audit_outbox ADD COLUMN IF NOT EXISTS line_written BOOLEAN NOT NULL DEFAULT false;
"""

DOWNGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE audit_outbox DROP COLUMN IF EXISTS line_written;
"""


def upgrade() -> None:
    """Apply this revision."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Revert this revision."""
    op.execute(DOWNGRADE_SQL)
