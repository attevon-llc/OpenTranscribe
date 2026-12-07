"""Drop what two removed features left in the database (v0.8.0).

Why
---
Two features were deleted from v0.8.0 and each left stored state that nothing reads or writes:

* ``file_pipeline_timing.cpu_transcribe_worker_cold`` (v360): whether a file's CPU-Whisper task was
  the first on its Celery worker. The Python CPU Whisper path, its ``cpu-transcribe`` queue and
  its worker are gone (CPU transcription is an engine job), so the column can never be set again.
* the ``system_settings`` row ``transcription.hf_access_token_encrypted``: the encrypted
  Hugging Face token an admin stored for gated model downloads. Every catalog and engine model is
  ungated and downloads are anonymous, so the stored-token service and ``/admin/hf-token`` are
  gone and an upgraded install would otherwise keep an unread secret at rest.

Deleting the row is deliberate, not tidiness: a credential that nothing uses should not outlive
the feature that needed it. No transcript, speaker or other setting is touched.

Every statement is idempotent, so the startup runner can re-run it over its own partial output.
``DROP COLUMN`` is a catalogue change that rewrites nothing; it takes a brief ACCESS EXCLUSIVE
lock, so it waits at most 30 s.

Detection: this revision leaves nothing behind to key on, so the startup runner's arm keys on
the ABSENCE of everything it removes (the v379 shape): the column gone and the row gone.

The downgrade only re-adds the empty column: the cold-start flags and the token are not
recoverable.

Revision ID: v486_drop_removed_feature_leftovers
Revises: v484_add_media_file_asr_task
Create Date: 2026-12-07
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v486_drop_removed_feature_leftovers"
down_revision = "v484_add_media_file_asr_task"
branch_labels = None
depends_on = None

#: The ``system_settings.key`` of the stored Hugging Face credential this revision deletes
#: (spelled out in the SQL below, which the consistency test checks against this constant).
REMOVED_SETTING_KEY = "transcription.hf_access_token_encrypted"

#: Module-level so the consistency test can replay the real statements.
UPGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE file_pipeline_timing
    DROP COLUMN IF EXISTS cpu_transcribe_worker_cold;
DELETE FROM system_settings
 WHERE key = 'transcription.hf_access_token_encrypted';
"""

DOWNGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE file_pipeline_timing
    ADD COLUMN IF NOT EXISTS cpu_transcribe_worker_cold VARCHAR(8);
"""


def upgrade() -> None:
    """Drop the column and delete the stored token."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Re-add the empty column; the flags and the token are not recoverable."""
    op.execute(DOWNGRADE_SQL)
