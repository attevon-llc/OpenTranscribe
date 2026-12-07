"""Drop the speaker-count inputs: diarization detects any number of speakers itself.

Why
---
Owner ruling 2026-12-06: the engine finds the number of speakers from embeddings and a
similarity threshold, so a minimum, a maximum or an exact count is no longer an input anywhere
(engine API, backend, settings, API, UI). What was stored for them goes:

* ``media_file.requested_min_speakers`` / ``requested_max_speakers`` / ``requested_num_speakers``
  (v433): the per-file request a retry re-dispatched;
* ``watch_source.min_speakers`` / ``max_speakers`` (v366): a watch source's override;
* the ``user_setting`` rows ``transcription_min_speakers``, ``transcription_max_speakers`` and
  ``transcription_speaker_prompt_behavior``: the saved range and how the upload wizard
  prompted for it (the behaviour only decided how the range was prompted).

No transcript, speaker, voiceprint or profile is touched. Every statement is idempotent, so the
startup runner can re-run it over its own partial output. ``DROP COLUMN`` is a catalogue change
that rewrites nothing; it takes a brief ACCESS EXCLUSIVE lock, so it waits at most 30 s.

Detection: this revision leaves nothing behind to key on, so the startup runner's arm keys on the
ABSENCE of everything it removes (the v379 shape): both column groups gone and no saved row left.
``DETECT_SQL`` is the row half of that predicate and is read from this file, so detection and the
delete cannot drift apart.

The downgrade only re-adds the empty columns: the values are not recoverable, and the saved
settings simply fall back to nothing (the pre-revision code defaulted them).

Revision ID: v483_drop_speaker_count_inputs
Revises: v482_add_media_playback_profile
Create Date: 2026-12-06
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v483_drop_speaker_count_inputs"
down_revision = "v482_add_media_playback_profile"
branch_labels = None
depends_on = None

#: The ``user_setting.setting_key`` values this revision deletes (spelled out in the SQL below,
#: which the consistency test checks against this tuple).
SETTING_KEYS = (
    "transcription_min_speakers",
    "transcription_max_speakers",
    "transcription_speaker_prompt_behavior",
)

#: Module-level so the consistency test can replay the real statements.
UPGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE media_file
    DROP COLUMN IF EXISTS requested_min_speakers,
    DROP COLUMN IF EXISTS requested_max_speakers,
    DROP COLUMN IF EXISTS requested_num_speakers;
ALTER TABLE watch_source
    DROP COLUMN IF EXISTS min_speakers,
    DROP COLUMN IF EXISTS max_speakers;
DELETE FROM user_setting
 WHERE setting_key IN (
     'transcription_min_speakers',
     'transcription_max_speakers',
     'transcription_speaker_prompt_behavior'
 );
"""

#: Whether any saved row is left: the row half of the startup runner's detection arm.
DETECT_SQL = """
SELECT EXISTS(
    SELECT 1 FROM user_setting
     WHERE setting_key IN (
         'transcription_min_speakers',
         'transcription_max_speakers',
         'transcription_speaker_prompt_behavior'
     )
)
"""

DOWNGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE media_file
    ADD COLUMN IF NOT EXISTS requested_min_speakers INTEGER,
    ADD COLUMN IF NOT EXISTS requested_max_speakers INTEGER,
    ADD COLUMN IF NOT EXISTS requested_num_speakers INTEGER;
ALTER TABLE watch_source
    ADD COLUMN IF NOT EXISTS min_speakers INTEGER,
    ADD COLUMN IF NOT EXISTS max_speakers INTEGER;
"""


def upgrade() -> None:
    """Drop the columns and delete the saved settings."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Re-add the empty columns; the values are not recoverable."""
    op.execute(DOWNGRADE_SQL)
