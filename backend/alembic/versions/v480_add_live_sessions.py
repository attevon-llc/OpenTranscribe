"""Live transcription sessions: ``live_session``, ``live_session_checkpoint``, ``media_file.live``.

Why
---
v0.8.0 transcribes a microphone stream while it is spoken (issue #69,
the v0.8.0 live transcription design notes). The browser talks to the engine
directly with a short-lived token that Python mints; this revision adds the durable record that
says whether a session is alive (the token's ``exp`` bounds only the connect):

* ``live_session``: one row per session, one ``media_file`` per session (``media_file_id``
  UNIQUE), the lifecycle ``state`` and the timestamps the live sweeper pages on.
* ``live_session_checkpoint``: the engine's 30-second snapshots, idempotent on
  ``(live_session_id, seq)``, deleted once the draft is built.
* ``media_file.live``: marks a recording still being made, so stuck-file recovery leaves it to
  the sweeper while its session is not ``ended``.

Affected deployments: all. The tables start empty and stay empty until someone starts a live
session; ``ADD COLUMN ... NOT NULL DEFAULT false`` is metadata only on PostgreSQL 11+.

Indexes, each named for the query it serves (query-plan tests: ``test_live_session_query_plans``):

* ``ix_live_session_state_heartbeat (state, last_heartbeat_at, id)``: the sweeper, one state
  ordered by its last sign of life and keyset-paged on ``(last_heartbeat_at, id)``.
* ``ix_live_session_user_state (user_id, state)``: the per-user session cap.
* ``ix_live_session_organization``: the ``ON DELETE CASCADE`` of an organization.
* ``ix_media_file_live (id) WHERE live``: the live files, for the sweeper's join with their
  sessions (the recovery exclusion needs no index of its own: it looks a candidate's session up by
  the unique ``media_file_id``). NOT built by this revision: ``migrations._retry_concurrent_indexes``
  builds it ``CONCURRENTLY`` after the upgrade (definition ``app/db/live_indexes.py``), like v463's
  trash index, and no detection rung requires it.

Downgrade drops the two tables and the column. It destroys only data this revision created.

Revision ID: v480_add_live_sessions
Revises: v479_add_voiceprint_upgrade
Create Date: 2026-12-06
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v480_add_live_sessions"
down_revision = "v479_add_voiceprint_upgrade"
branch_labels = None
depends_on = None

#: Literal SQL so the migration-safety guard reads all of it. The consistency test compares the
#: CHECK bodies and index columns with ``app.models.live_session``.
UPGRADE_SQL = """
ALTER TABLE media_file ADD COLUMN IF NOT EXISTS live BOOLEAN NOT NULL DEFAULT false;

CREATE TABLE IF NOT EXISTS live_session (
    id SERIAL CONSTRAINT live_session_pkey PRIMARY KEY,
    uuid UUID NOT NULL CONSTRAINT live_session_uuid_key UNIQUE,
    media_file_id INTEGER NOT NULL CONSTRAINT live_session_media_file_id_key UNIQUE CONSTRAINT live_session_media_file_id_fkey REFERENCES media_file(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL CONSTRAINT live_session_user_id_fkey REFERENCES "user"(id) ON DELETE CASCADE,
    organization_id INTEGER CONSTRAINT live_session_organization_id_fkey REFERENCES organization(id) ON DELETE CASCADE,
    engine_id VARCHAR(128) NOT NULL,
    state VARCHAR(16) NOT NULL DEFAULT 'minted',
    language VARCHAR(16) NOT NULL,
    engine_requested VARCHAR(32) NOT NULL,
    engine_resolved VARCHAR(32) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    opened_at TIMESTAMPTZ,
    last_heartbeat_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at TIMESTAMPTZ,
    end_reason VARCHAR(32),
    archive JSONB,
    checkpoint_seq INTEGER NOT NULL DEFAULT 0
);
-- Query: the sweeper, one state ordered by last sign of life, keyset-paged on (heartbeat, id).
CREATE INDEX IF NOT EXISTS ix_live_session_state_heartbeat
    ON live_session (state, last_heartbeat_at, id);
-- Query: this user's unfinished sessions (the per-user cap).
CREATE INDEX IF NOT EXISTS ix_live_session_user_state ON live_session (user_id, state);
-- ON DELETE CASCADE from organization must not scan the table.
CREATE INDEX IF NOT EXISTS ix_live_session_organization
    ON live_session (organization_id) WHERE organization_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS live_session_checkpoint (
    id SERIAL CONSTRAINT live_session_checkpoint_pkey PRIMARY KEY,
    live_session_id INTEGER NOT NULL CONSTRAINT live_session_checkpoint_live_session_id_fkey REFERENCES live_session(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_live_session_checkpoint_seq UNIQUE (live_session_id, seq)
);

DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_live_session_state') THEN
        ALTER TABLE live_session ADD CONSTRAINT ck_live_session_state
            CHECK (state IN ('minted', 'open', 'ending', 'ended', 'abandoned', 'recovered'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'ck_live_session_engine_resolved') THEN
        ALTER TABLE live_session ADD CONSTRAINT ck_live_session_engine_resolved
            CHECK (engine_resolved IN ('nvidia_streaming', 'parakeet', 'whisper'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_live_session_values') THEN
        ALTER TABLE live_session ADD CONSTRAINT ck_live_session_values
            CHECK (checkpoint_seq >= 0
                   AND (archive IS NULL OR jsonb_typeof(archive) = 'object'));
    END IF;
END $$;
"""

DOWNGRADE_SQL = """
DROP TABLE IF EXISTS live_session_checkpoint;
DROP TABLE IF EXISTS live_session;
DROP INDEX IF EXISTS ix_media_file_live;
ALTER TABLE media_file DROP COLUMN IF EXISTS live;
"""


def upgrade() -> None:
    """Create the tables and the column."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Drop what ``upgrade`` created."""
    op.execute(DOWNGRADE_SQL)
