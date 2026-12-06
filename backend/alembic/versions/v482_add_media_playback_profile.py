"""``media_file.playback_profile``: how a browser plays the original (v0.8.0, on-demand playback).

Why
---
v0.8.0 replaces the stored AAC/M4A ``.playback.m4a`` renditions (issue #1054) with on-demand HLS
sessions served by the engine (``docs/design/v080_media_playback_plan.md``). The server decides
once, at preprocess, which route plays a file (``direct`` | ``hls_video`` | ``hls_audio``) and
keeps the answer, with the facts it came from, in one JSONB document:
``{"v": 1, "route": ..., "route_no_video": ..., "mime": ..., "family": ..., "vcodec": ...,
"acodec": ..., "width": ..., "height": ..., "fps": ..., "duration": ..., "audio_stream_index": ...}``
(written only by ``services/playback/queries.store_profile``).

NULL means "not probed yet" (a row from before this revision, until the
``media.backfill_playback_profiles`` task reaches it). It reads as ``direct``, which is what it did
before the column existed. ``playback_path`` stays: it is NULL under ``on_demand`` and names the
pre-rendered playlist under ``pre_render`` (follow-up).

The CHECK keeps the column a JSON object (never a scalar or array), so a reader can index into it.
The column is nullable with no default, which PostgreSQL adds without rewriting the table; the CHECK
is added ``NOT VALID`` and validated, which on an all-NULL column scans once and takes no
``ACCESS EXCLUSIVE`` lock beyond the short ``ALTER``. The backfill pages by ``media_file.id``
cursor, which the primary key serves, so no index is added.

Revision ID: v482_add_media_playback_profile
Revises: v479_add_voiceprint_upgrade
Create Date: 2026-12-06

Numbering: chained after v479 on a lane (v480 and v481 belong to the live-sessions and
model-licence lanes); the coordinator re-chains it at merge (``backend/alembic/CLAUDE.md``).
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v482_add_media_playback_profile"
down_revision = "v479_add_voiceprint_upgrade"
branch_labels = None
depends_on = None

#: Module-level so the consistency test replays the real statements.
UPGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE media_file ADD COLUMN IF NOT EXISTS playback_profile JSONB NULL;
DO $$
BEGIN
    -- Created last: the detection arm keys on it.
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'ck_media_file_playback_profile_object'
    ) THEN
        ALTER TABLE media_file ADD CONSTRAINT ck_media_file_playback_profile_object
            CHECK (playback_profile IS NULL
                   OR jsonb_typeof(playback_profile) = 'object') NOT VALID;
    END IF;
END $$;
ALTER TABLE media_file VALIDATE CONSTRAINT ck_media_file_playback_profile_object;
"""

DOWNGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE media_file DROP CONSTRAINT IF EXISTS ck_media_file_playback_profile_object;
ALTER TABLE media_file DROP COLUMN IF EXISTS playback_profile;
"""


def upgrade() -> None:
    """Add the column and its object-only CHECK."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Drop the CHECK and the column (the stored profiles are derived and can be re-probed)."""
    op.execute(DOWNGRADE_SQL)
