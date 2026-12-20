"""The voiceprint upgrade's run, item and review tables, and a profile's voice state (v0.8.0, Wave E).

Why
---
v0.8.0 replaces the v3 (512-d) and v4 (256-d) speaker embeddings with one pyannote community-1
space (the v0.8.0 speaker-embedding cutover design notes). Every recording is re-embedded from its stored
segment timestamps, profiles are rebuilt, machine-assigned identities are re-checked, and the
legacy indexes are deleted. That job is long, throttled, resumable and reports progress, so it
needs durable state in Postgres:

* ``voiceprint_upgrade_run``: one row per run (state machine, phase, keyset cursor, throttle,
  totals, the engine's model fingerprint). A partial unique index allows at most ONE open run,
  which makes startup detection idempotent across replicas (``INSERT ... ON CONFLICT DO NOTHING``).
* ``voiceprint_upgrade_item``: one row per in-scope speaker, with the file-level phase and
  ``file_order`` (= ``-media_file_id``, newest first) the cursor pages by.
* ``speaker_identity_review``: the queue of identities a person must look at (a machine
  re-match that disagrees, a low-confidence match, an outlier, a voice too unclear to use,
  media that is gone). ``confidence`` is RAW cosine, never OpenSearch's ``(1 + cosine) / 2``.
* ``speaker_profile.voice_state`` (``ok`` | ``needs_sample``): a profile left with no member
  vector shows "add a recording to re-enable voice matching" instead of silently never matching.

Why a new review table, not ``speaker.suggested_name`` or the identity history
------------------------------------------------------------------------------
A ``suggested_name`` whose ``suggestion_source`` is ``voice_match``/``profile_match`` at
confidence >= 0.75 BECOMES the canonical label (``utils/speaker_labels.canonical_speaker_label``),
so writing a re-match candidate there is the silent relabel the owner ruled out. The identity
history (``speaker_identity_event``) records what happened; it is not a queue of open questions
and its rows are immutable. No existing surface fits.

Affected deployments: all. The tables start empty and stay empty on a fresh install (no legacy
index, so no run is created). On an upgraded install the first v0.8.0 boot creates the run.

The new tables are new and empty, so every statement is idempotent and takes no long lock. The
``speaker_profile`` change is ``ADD COLUMN ... NOT NULL DEFAULT`` (metadata only on PostgreSQL 11+)
and its CHECK is added ``NOT VALID`` and then validated: ``speaker_profile`` is small and the
validation holds no ``ACCESS EXCLUSIVE`` lock.

Indexes, each named for the query it serves (query-plan tests: ``test_voiceprint_upgrade_query_plans``):

* ``uq_voiceprint_upgrade_run_open``: at most one open run.
* ``uq_voiceprint_upgrade_item_run_speaker``: one item per speaker per run; the keyset of the
  CSV export (``repository.review_csv_page``, kind ``skipped``) and of the rematch phases.
* ``ix_voiceprint_upgrade_item_cursor (run_id, status, phase, file_order, speaker_id)``: the
  next pending file (``repository.claim_next_file``).
* ``ix_voiceprint_upgrade_item_done_recent (run_id, updated_at) WHERE status = 'done'``: the
  last-15-minutes rate behind the admin page's ETA.
* ``ix_voiceprint_upgrade_item_speaker`` and ``..._media_file``: the ``ON DELETE CASCADE`` of a
  speaker or a file (a purge must not scan every item); the second also serves the claimed
  file's pending items (a handful of rows per file, so no ``(run_id, media_file_id)`` index).
* ``ix_speaker_identity_review_owner_open`` and ``..._org_open``: a user's and an org admin's open
  queue, newest first, keyset-paged on ``(created_at, id)``.
* ``uq_speaker_identity_review_open``: at most one open review per speaker and reason, so a
  resumed run cannot duplicate one.
* ``ix_speaker_identity_review_run (run_id, id)``: the CSV export (kind ``review``).
* the plain and partial single-column indexes on the review's other foreign keys, for the
  cascade and ``SET NULL`` of a speaker, file, user, organization or profile deletion.

Downgrade drops the three tables and the column. It destroys only data this revision created.

Revision ID: v479_add_voiceprint_upgrade
Revises: v478_add_pipeline_stage_record
Create Date: 2026-12-05
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v479_add_voiceprint_upgrade"
down_revision = "v478_add_pipeline_stage_record"
branch_labels = None
depends_on = None

#: Literal SQL so the migration-safety guard reads all of it. The consistency test compares the
#: CHECK bodies and index columns with ``app.models.voiceprint_upgrade``, and
#: ``test_voiceprint_upgrade_vocab_matches_checks`` compares the CHECK literals with the enums
#: of ``app.services.voiceprint_upgrade.vocab``.
UPGRADE_SQL = """
CREATE TABLE IF NOT EXISTS voiceprint_upgrade_run (
    id SERIAL CONSTRAINT voiceprint_upgrade_run_pkey PRIMARY KEY,
    uuid UUID NOT NULL CONSTRAINT voiceprint_upgrade_run_uuid_key UNIQUE,
    state TEXT NOT NULL DEFAULT 'running',
    pause_reason TEXT,
    phase TEXT NOT NULL DEFAULT 'prepare',
    cursor JSONB NOT NULL DEFAULT '{}'::jsonb,
    throttle_pct SMALLINT NOT NULL DEFAULT 25,
    legacy_kind TEXT NOT NULL,
    source_index TEXT NOT NULL,
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    totals JSONB NOT NULL DEFAULT '{}'::jsonb,
    engine_fingerprint JSONB,
    started_by_user_id INTEGER CONSTRAINT voiceprint_upgrade_run_started_by_user_id_fkey REFERENCES "user"(id) ON DELETE SET NULL
);
COMMENT ON COLUMN voiceprint_upgrade_run.started_by_user_id IS
    'NULL = started automatically at boot (or the starting account was erased)';
-- Query: the open run (startup detection, the maintenance guards, the admin page). At most one.
CREATE UNIQUE INDEX IF NOT EXISTS uq_voiceprint_upgrade_run_open
    ON voiceprint_upgrade_run ((TRUE))
    WHERE state IN ('running', 'paused', 'stopped', 'verifying');

CREATE TABLE IF NOT EXISTS voiceprint_upgrade_item (
    id BIGSERIAL CONSTRAINT voiceprint_upgrade_item_pkey PRIMARY KEY,
    run_id INTEGER NOT NULL CONSTRAINT voiceprint_upgrade_item_run_id_fkey REFERENCES voiceprint_upgrade_run(id) ON DELETE CASCADE,
    speaker_id INTEGER NOT NULL CONSTRAINT voiceprint_upgrade_item_speaker_id_fkey REFERENCES speaker(id) ON DELETE CASCADE,
    media_file_id INTEGER NOT NULL CONSTRAINT voiceprint_upgrade_item_media_file_id_fkey REFERENCES media_file(id) ON DELETE CASCADE,
    phase SMALLINT NOT NULL,
    file_order BIGINT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    reason TEXT,
    attempts SMALLINT NOT NULL DEFAULT 0,
    quality REAL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
COMMENT ON COLUMN voiceprint_upgrade_item.file_order IS
    'minus media_file_id: ascending order is newest file first';
COMMENT ON COLUMN voiceprint_upgrade_item.quality IS
    'the engine''s intra-window cosine for the windows used: RAW cosine, never the OpenSearch score';
-- Queries: one item per speaker per run (idempotent scope insert, rematch keyset, skipped CSV).
CREATE UNIQUE INDEX IF NOT EXISTS uq_voiceprint_upgrade_item_run_speaker
    ON voiceprint_upgrade_item (run_id, speaker_id);
-- Query: the next pending file of a phase, newest first (claim_next_file).
CREATE INDEX IF NOT EXISTS ix_voiceprint_upgrade_item_cursor
    ON voiceprint_upgrade_item (run_id, status, phase, file_order, speaker_id);
-- Query: items finished in the last N minutes (the rate behind the ETA).
CREATE INDEX IF NOT EXISTS ix_voiceprint_upgrade_item_done_recent
    ON voiceprint_upgrade_item (run_id, updated_at) WHERE status = 'done';
-- ON DELETE CASCADE from speaker and media_file: the delete must not scan every item. The
-- media_file index also serves the claimed file's pending items (a file has a few speakers, so
-- the run filter is applied to a handful of rows).
CREATE INDEX IF NOT EXISTS ix_voiceprint_upgrade_item_speaker
    ON voiceprint_upgrade_item (speaker_id);
CREATE INDEX IF NOT EXISTS ix_voiceprint_upgrade_item_media_file
    ON voiceprint_upgrade_item (media_file_id);

CREATE TABLE IF NOT EXISTS speaker_identity_review (
    id SERIAL CONSTRAINT speaker_identity_review_pkey PRIMARY KEY,
    uuid UUID NOT NULL CONSTRAINT speaker_identity_review_uuid_key UNIQUE,
    run_id INTEGER CONSTRAINT speaker_identity_review_run_id_fkey REFERENCES voiceprint_upgrade_run(id) ON DELETE SET NULL,
    speaker_id INTEGER NOT NULL CONSTRAINT speaker_identity_review_speaker_id_fkey REFERENCES speaker(id) ON DELETE CASCADE,
    media_file_id INTEGER NOT NULL CONSTRAINT speaker_identity_review_media_file_id_fkey REFERENCES media_file(id) ON DELETE CASCADE,
    owner_user_id INTEGER NOT NULL CONSTRAINT speaker_identity_review_owner_user_id_fkey REFERENCES "user"(id) ON DELETE CASCADE,
    organization_id INTEGER CONSTRAINT speaker_identity_review_organization_id_fkey REFERENCES organization(id) ON DELETE CASCADE,
    reason TEXT NOT NULL,
    current_profile_id INTEGER CONSTRAINT speaker_identity_review_current_profile_id_fkey REFERENCES speaker_profile(id) ON DELETE SET NULL,
    candidate_profile_id INTEGER CONSTRAINT speaker_identity_review_candidate_profile_id_fkey REFERENCES speaker_profile(id) ON DELETE SET NULL,
    confidence REAL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at TIMESTAMPTZ,
    resolved_by_user_id INTEGER CONSTRAINT speaker_identity_review_resolved_by_user_id_fkey REFERENCES "user"(id) ON DELETE SET NULL,
    resolution TEXT
);
COMMENT ON COLUMN speaker_identity_review.confidence IS
    'RAW cosine of the speaker voice to the candidate profile, never the OpenSearch (1 + cosine) / 2 score';
-- Query: one user's open reviews, newest first (list_reviews, owner scope).
CREATE INDEX IF NOT EXISTS ix_speaker_identity_review_owner_open
    ON speaker_identity_review (owner_user_id, created_at DESC, id DESC)
    WHERE resolved_at IS NULL;
-- Query: an organization's open reviews, newest first (list_reviews, org-admin scope).
CREATE INDEX IF NOT EXISTS ix_speaker_identity_review_org_open
    ON speaker_identity_review (organization_id, created_at DESC, id DESC)
    WHERE resolved_at IS NULL AND organization_id IS NOT NULL;
-- Idempotent creation: a resumed run cannot open the same question twice.
CREATE UNIQUE INDEX IF NOT EXISTS uq_speaker_identity_review_open
    ON speaker_identity_review (speaker_id, reason) WHERE resolved_at IS NULL;
-- Query: the review CSV of one run, keyset-paged on id.
CREATE INDEX IF NOT EXISTS ix_speaker_identity_review_run
    ON speaker_identity_review (run_id, id);
-- ON DELETE CASCADE / SET NULL from speaker, file, user, organization and profile.
CREATE INDEX IF NOT EXISTS ix_speaker_identity_review_speaker
    ON speaker_identity_review (speaker_id);
CREATE INDEX IF NOT EXISTS ix_speaker_identity_review_media_file
    ON speaker_identity_review (media_file_id);
CREATE INDEX IF NOT EXISTS ix_speaker_identity_review_owner
    ON speaker_identity_review (owner_user_id);
CREATE INDEX IF NOT EXISTS ix_speaker_identity_review_organization
    ON speaker_identity_review (organization_id) WHERE organization_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_speaker_identity_review_current_profile
    ON speaker_identity_review (current_profile_id) WHERE current_profile_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_speaker_identity_review_candidate_profile
    ON speaker_identity_review (candidate_profile_id) WHERE candidate_profile_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_speaker_identity_review_resolved_by
    ON speaker_identity_review (resolved_by_user_id) WHERE resolved_by_user_id IS NOT NULL;

DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'ck_voiceprint_upgrade_run_state') THEN
        ALTER TABLE voiceprint_upgrade_run ADD CONSTRAINT ck_voiceprint_upgrade_run_state
            CHECK (state IN ('running', 'paused', 'stopped', 'verifying', 'complete', 'failed'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'ck_voiceprint_upgrade_run_phase') THEN
        ALTER TABLE voiceprint_upgrade_run ADD CONSTRAINT ck_voiceprint_upgrade_run_phase
            CHECK (phase IN ('prepare', 'embed_1', 'rebuild_profiles_1', 'embed_2',
                             'rebuild_profiles_2', 'embed_3', 'rebuild_clusters', 'rematch',
                             'catchup', 'verify', 'finish'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'ck_voiceprint_upgrade_run_throttle') THEN
        ALTER TABLE voiceprint_upgrade_run ADD CONSTRAINT ck_voiceprint_upgrade_run_throttle
            CHECK (throttle_pct BETWEEN 5 AND 100);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'ck_voiceprint_upgrade_run_legacy_kind') THEN
        ALTER TABLE voiceprint_upgrade_run ADD CONSTRAINT ck_voiceprint_upgrade_run_legacy_kind
            CHECK (legacy_kind IN ('v3', 'v4'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'ck_voiceprint_upgrade_run_json') THEN
        ALTER TABLE voiceprint_upgrade_run ADD CONSTRAINT ck_voiceprint_upgrade_run_json
            CHECK (jsonb_typeof(cursor) = 'object' AND jsonb_typeof(totals) = 'object'
                   AND (engine_fingerprint IS NULL OR jsonb_typeof(engine_fingerprint) = 'object'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'ck_voiceprint_upgrade_item_phase') THEN
        ALTER TABLE voiceprint_upgrade_item ADD CONSTRAINT ck_voiceprint_upgrade_item_phase
            CHECK (phase BETWEEN 1 AND 3);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'ck_voiceprint_upgrade_item_status') THEN
        ALTER TABLE voiceprint_upgrade_item ADD CONSTRAINT ck_voiceprint_upgrade_item_status
            CHECK (status IN ('pending', 'done', 'skipped_media_missing', 'skipped_privacy',
                              'failed', 'review'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'ck_voiceprint_upgrade_item_file_order') THEN
        ALTER TABLE voiceprint_upgrade_item ADD CONSTRAINT ck_voiceprint_upgrade_item_file_order
            CHECK (file_order = -media_file_id);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'ck_speaker_identity_review_reason') THEN
        ALTER TABLE speaker_identity_review ADD CONSTRAINT ck_speaker_identity_review_reason
            CHECK (reason IN ('rematch_disagrees', 'low_confidence', 'outlier', 'low_quality',
                              'media_missing'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'ck_speaker_identity_review_resolution') THEN
        ALTER TABLE speaker_identity_review ADD CONSTRAINT ck_speaker_identity_review_resolution
            CHECK (resolution IS NULL OR resolution IN ('kept', 'accepted', 'unlinked', 'gone'));
    END IF;
END $$;

ALTER TABLE speaker_profile ADD COLUMN IF NOT EXISTS voice_state TEXT NOT NULL DEFAULT 'ok';
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'ck_speaker_profile_voice_state') THEN
        ALTER TABLE speaker_profile ADD CONSTRAINT ck_speaker_profile_voice_state
            CHECK (voice_state IN ('ok', 'needs_sample')) NOT VALID;
        ALTER TABLE speaker_profile VALIDATE CONSTRAINT ck_speaker_profile_voice_state;
    END IF;
END $$;
"""

DOWNGRADE_SQL = """
DROP TABLE IF EXISTS speaker_identity_review;
DROP TABLE IF EXISTS voiceprint_upgrade_item;
DROP TABLE IF EXISTS voiceprint_upgrade_run;
ALTER TABLE speaker_profile DROP CONSTRAINT IF EXISTS ck_speaker_profile_voice_state;
ALTER TABLE speaker_profile DROP COLUMN IF EXISTS voice_state;
"""


def upgrade() -> None:
    """Apply this revision."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Revert this revision."""
    op.execute(DOWNGRADE_SQL)
