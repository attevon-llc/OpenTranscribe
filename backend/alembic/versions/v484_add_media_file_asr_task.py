"""Record which ASR task ran on a file, and drop the dead ``translated_text`` column (E-7).

Why
---
A file's transcript is either the spoken language or its English translation, and nothing
recorded which. The engine's request carries ``ASR_TASK_TRANSLATE``, but a family that cannot
translate transcribes instead, and a cloud provider without translation drops it with a log
line. ``media_file.asr_task`` (``transcribe`` | ``translate``) now stores the task that RAN: the
engine echoes it in ``Provenance.asr_task`` and the cloud path sets it from what it asked of
the provider. ``NULL`` means a transcript saved before this revision.

``media_file.translated_text`` was written only as ``None`` (upload, reprocess clear) and read by
nothing, so it goes in the same revision: ``DROP COLUMN`` is a catalogue change that rewrites
nothing, and no row ever held a value.

Affected deployments: all. ``ADD COLUMN`` of a nullable column without a default is metadata
only; the CHECK is added ``NOT VALID`` and then validated, which scans ``media_file`` under a
``SHARE UPDATE EXCLUSIVE`` lock (writes continue). Both statements wait at most 30 s for their
lock.

Detection: the startup runner's arm keys on ``ck_media_file_asr_task``, the last object this
revision creates (the drop shares its transaction).

The downgrade drops the column and its CHECK and re-adds the empty ``translated_text``; the
recorded tasks are not recoverable.

Revision ID: v484_add_media_file_asr_task
Revises: v483_drop_speaker_count_inputs
Create Date: 2026-12-06
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v484_add_media_file_asr_task"
down_revision = "v483_drop_speaker_count_inputs"
branch_labels = None
depends_on = None

#: Module-level so the consistency test can replay the real statements.
UPGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE media_file ADD COLUMN IF NOT EXISTS asr_task TEXT NULL;
ALTER TABLE media_file DROP COLUMN IF EXISTS translated_text;
DO $$
BEGIN
    -- Created last: the detection arm keys on it.
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'ck_media_file_asr_task'
    ) THEN
        ALTER TABLE media_file ADD CONSTRAINT ck_media_file_asr_task
            CHECK (asr_task IS NULL OR asr_task IN ('transcribe', 'translate')) NOT VALID;
    END IF;
END $$;
ALTER TABLE media_file VALIDATE CONSTRAINT ck_media_file_asr_task;
"""

DOWNGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE media_file DROP CONSTRAINT IF EXISTS ck_media_file_asr_task;
ALTER TABLE media_file DROP COLUMN IF EXISTS asr_task;
ALTER TABLE media_file ADD COLUMN IF NOT EXISTS translated_text TEXT NULL;
"""


def upgrade() -> None:
    """Add ``asr_task`` with its CHECK and drop ``translated_text``."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Drop ``asr_task`` and its CHECK; restore the empty ``translated_text``."""
    op.execute(DOWNGRADE_SQL)
