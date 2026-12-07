"""Where a file came from: ``media_file.source_kind`` (v0.10.0, transcript import #797).

Why
---
An imported transcript is a ``MediaFile`` with segments and no media (plan
``docs/design/v0100_plan.md`` section 12, decisions D12-D14). Everything that must treat it
differently (reprocess, waveform, download, playback, the file page) needs one question answered
without guessing from a content type or a storage key: *did this file arrive as media, or as a
transcript?* ``source_kind`` is that answer.

* ``NULL`` means an upload, exactly what every existing row is, so nothing is backfilled and the
  column is catalog-only (nullable, no default).
* The closed set is ``upload``, ``import``, ``url`` and ``watch``. Only ``import`` is written
  today; the others are named so a later origin (a URL download, a watch folder) needs no new
  CHECK.

THIS REVISION BUILDS NO INDEX ITSELF. ``ix_media_file_user_source_kind (user_id, source_kind)
WHERE source_kind IS NOT NULL`` serves "my imported transcripts"; ``CREATE INDEX CONCURRENTLY``
waits for every transaction that can still see ``media_file``, so the runner builds it after the
upgrade (``app/db/source_kind_indexes.py`` through ``app.db.concurrent_indexes``), the way v463's
trash index and v480's live-file index are built. The partial predicate keeps it as small as the
number of imported files.

``ck_media_file_source_kind`` is the detection marker. It is added ``NOT VALID`` then validated
(validation takes only ``SHARE UPDATE EXCLUSIVE``, which does not block writes), under a 30 s
``lock_timeout``. The downgrade drops the index, the CHECK and the column, which DISCARDS which
files were imported (they then read as uploads and, having no media, as broken ones).

Revision ID: v494_add_media_file_source_kind
Revises: v493_add_summary_prompt_template_fields
Create Date: 2026-12-07
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v494_add_media_file_source_kind"
down_revision = "v493_add_summary_prompt_template_fields"
branch_labels = None
depends_on = None

#: Module-level so the consistency test can replay the real statements.
UPGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE media_file ADD COLUMN IF NOT EXISTS source_kind VARCHAR(20) NULL;
DO $$ BEGIN
    -- Created last: the detection arm keys on it.
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_media_file_source_kind') THEN
        ALTER TABLE media_file ADD CONSTRAINT ck_media_file_source_kind
            CHECK (source_kind IS NULL
                   OR source_kind IN ('upload', 'import', 'url', 'watch')) NOT VALID;
    END IF;
END $$;
ALTER TABLE media_file VALIDATE CONSTRAINT ck_media_file_source_kind;
"""

DOWNGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
DROP INDEX IF EXISTS ix_media_file_user_source_kind;
ALTER TABLE media_file DROP CONSTRAINT IF EXISTS ck_media_file_source_kind;
ALTER TABLE media_file DROP COLUMN IF EXISTS source_kind;
"""


def upgrade() -> None:
    """Add the column and its CHECK; the index is built after the upgrade."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Drop the index, the CHECK and the column."""
    op.execute(DOWNGRADE_SQL)
