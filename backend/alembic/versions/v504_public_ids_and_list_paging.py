"""A public uuid for custom vocabulary terms, and the indexes behind three cursor-paged lists.

Why
---
Integer keys stay inside, public UUIDs go on the wire (BE-10). ``custom_vocabulary`` was the one
table the API exposes by its integer primary key (``PUT``/``DELETE /api/custom-vocabulary/{id}``)
with no ``uuid`` column to use instead. This revision adds it.

The speaker profile list and the watch-source email config lists now page by keyset cursor
(``app.db.keyset``, ruling K11): each page is ``ORDER BY <keys> LIMIT n + 1`` after the cursor.
An index on exactly those keys lets PostgreSQL read one page as a range scan instead of sorting
the whole set. The SCIM token list pages on ``id DESC``, which the primary key already serves.

What it does
------------
* ``custom_vocabulary.uuid``: ``UUID NOT NULL DEFAULT gen_random_uuid()``. The volatile default
  fills every existing row while the column is added (the backfill), so the column is never
  NULL and needs no separate ``SET NOT NULL``. The application writes uuid7 values
  (``app.utils.uuid7``); the server default covers raw-SQL inserts. ``uq_custom_vocabulary_uuid``
  is the named unique index the lookup uses.
* ``ix_speaker_profile_org_id_id`` on ``speaker_profile (organization_id, id)``: the profile list
  of one tenant, in id order.
* ``ix_email_notification_config_name_id`` on ``email_notification_config (name, id)``: both
  email config lists, in name order with id as the tie-break.

All three tables are small (one row per vocabulary term, per named person, per mailer), so the
indexes are built inside the upgrade transaction under ``SET LOCAL lock_timeout`` (the v498
precedent); a busy table makes the upgrade fail fast rather than wait. Every statement is
idempotent: a re-run changes nothing.

The detection arm keys on ``ix_email_notification_config_name_id``, the last object created.
The downgrade drops the three indexes and the column; the uuids are derived data (a re-upgrade
mints new ones), so nothing a user wrote is lost.

Community edition: same behaviour; nothing here is edition-specific.

Revision ID: v504_public_ids_and_list_paging
Revises: v505_drop_model_licence_acceptance_recent_index
Create Date: 2026-12-18
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v504_public_ids_and_list_paging"
down_revision = "v505_drop_model_licence_acceptance_recent_index"
branch_labels = None
depends_on = None

#: Module-level so the consistency test replays the real statements.
UPGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE custom_vocabulary
  ADD COLUMN IF NOT EXISTS uuid UUID NOT NULL DEFAULT gen_random_uuid();
CREATE UNIQUE INDEX IF NOT EXISTS uq_custom_vocabulary_uuid ON custom_vocabulary (uuid);
CREATE INDEX IF NOT EXISTS ix_speaker_profile_org_id_id ON speaker_profile (organization_id, id);
CREATE INDEX IF NOT EXISTS ix_email_notification_config_name_id
  ON email_notification_config (name, id);
"""

DOWNGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
DROP INDEX IF EXISTS ix_email_notification_config_name_id;
DROP INDEX IF EXISTS ix_speaker_profile_org_id_id;
DROP INDEX IF EXISTS uq_custom_vocabulary_uuid;
ALTER TABLE custom_vocabulary DROP COLUMN IF EXISTS uuid;
"""


def upgrade() -> None:
    """Add the vocabulary uuid and the three paging indexes."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Drop the indexes and the vocabulary uuid (derived data, see the module docstring)."""
    op.execute(DOWNGRADE_SQL)
