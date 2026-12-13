"""Install the ``pg_trgm`` extension so substring search can use an index.

Why
---
Three searches match a typed fragment anywhere in a column (``ILIKE '%x%'``) and so read every row
of a table that grows with the product: the administrators' file pickers (``media_file.filename``
and ``title``), the admin account search and the share picker (``user.email`` and ``full_name``).
A B-tree cannot serve a leading wildcard; a GIN index over ``gin_trgm_ops`` can, for ``LIKE`` and
``ILIKE`` alike (PostgreSQL docs, pgtrgm, "Index Support").

What
----
``CREATE EXTENSION IF NOT EXISTS pg_trgm``. Nothing else: the four GIN indexes
(``ix_media_file_filename_trgm``, ``ix_media_file_title_trgm``, ``ix_user_email_trgm``,
``ix_user_full_name_trgm``) are declared on the models and built by
``migrations._retry_concurrent_indexes`` (``app/db/trigram_indexes.py``) with
``CREATE INDEX CONCURRENTLY`` after the upgrade, because a plain build would lock writes to
``media_file`` and ``user`` for as long as it takes. They are skipped, with a warning, while the
extension is missing. The extension is a *trusted* extension since PostgreSQL 13, so the database
owner may create it without superuser rights (``CREATE EXTENSION`` docs). A managed service must
allow it: RDS, Cloud SQL and Azure Database for PostgreSQL all ship it (Azure needs it in the
``azure.extensions`` allow-list first). The revision fails loudly where it cannot be created,
rather than leaving a deployment that looks migrated and searches slowly.

No data changes. Community edition: same behaviour; nothing here is edition-specific.

Downgrade
---------
Drops the four indexes (they depend on the extension, and ``DROP EXTENSION`` without ``CASCADE``
refuses while anything does) and then the extension. If an operator had installed ``pg_trgm``
for their own objects before this revision, the downgrade fails there instead of dropping them.

Revision ID: v500_add_pg_trgm_extension
Revises: v499_add_data_subject_request_and_export
Create Date: 2026-12-13
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v500_add_pg_trgm_extension"
down_revision = "v499_add_data_subject_request_and_export"
branch_labels = None
depends_on = None

EXTENSION = "pg_trgm"

#: Frozen copy of ``app.db.trigram_indexes`` names (pinned equal by the consistency test): a
#: revision must not import application code that a later release changes.
TRIGRAM_INDEX_NAMES = (
    "ix_media_file_filename_trgm",
    "ix_media_file_title_trgm",
    "ix_user_email_trgm",
    "ix_user_full_name_trgm",
)

UPGRADE_SQL = "CREATE EXTENSION IF NOT EXISTS pg_trgm;"

DOWNGRADE_SQL = """
DROP INDEX IF EXISTS ix_media_file_filename_trgm;
DROP INDEX IF EXISTS ix_media_file_title_trgm;
DROP INDEX IF EXISTS ix_user_email_trgm;
DROP INDEX IF EXISTS ix_user_full_name_trgm;
DROP EXTENSION IF EXISTS pg_trgm;
"""


def upgrade():
    """Install the extension."""
    op.execute(UPGRADE_SQL)


def downgrade():
    """Drop the indexes built on it, then the extension."""
    op.execute(DOWNGRADE_SQL)
