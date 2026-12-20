"""One persisted record per pipeline stage run (issue #1171, lane L1-H).

Why
---
``stage_timing`` (#1134, #1170) logs one line and observes two Prometheus collectors per stage.
Neither survives log rotation, and neither can answer "what did file X's stages look like" or
"what was the realtime factor of ``diarization`` on the last 50 files". ``file_pipeline_timing``
holds epoch markers per task, not stage runs. ``pipeline_stage_record`` stores one narrow row per
stage run, from the Python stages (``source = 'python'``) and from the engine's
``stage_timings`` (``source = 'engine'``), so a waterfall needs no extra probe.

What it does
------------
* ``pipeline_stage_record``: ``id`` (internal key), ``uuid`` (public key), the pipeline task id,
  ``file_id`` ``ON DELETE CASCADE`` (the records are part of the file and go with it), the stage
  name, source, start, duration, outcome, optional device and audio seconds (the realtime factor
  is computed in the query), and an ``extra`` object for the engine's transfer and decode figures.
* ``ix_pipeline_stage_record_file_started (file_id, started_at, id)``: the waterfall, keyset-paged
  on ``(started_at, id)``. ``ix_pipeline_stage_record_task_id (task_id)``: every record of a run.
* ``ck_pipeline_stage_record_values``, the last constraint, is the detection marker.

The table is new and empty, so every statement is idempotent and takes no long lock. Affected
deployments: all; the table stays empty until a pipeline stage runs. Downgrade drops the table
and the history with it.

Revision ID: v478_add_pipeline_stage_record
Revises: v477_add_search_tenant_move_runs
Create Date: 2026-12-05
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v478_add_pipeline_stage_record"
down_revision = "v477_add_search_tenant_move_runs"
branch_labels = None
depends_on = None

#: Literal SQL so the migration-safety guard reads all of it; the consistency test compares the
#: CHECK bodies and index columns with ``app.models.pipeline_stage_record``.
UPGRADE_SQL = """
CREATE TABLE IF NOT EXISTS pipeline_stage_record (
    id BIGSERIAL CONSTRAINT pipeline_stage_record_pkey PRIMARY KEY,
    uuid UUID NOT NULL CONSTRAINT pipeline_stage_record_uuid_key UNIQUE,
    task_id VARCHAR(64) NOT NULL,
    file_id INTEGER NOT NULL CONSTRAINT pipeline_stage_record_file_id_fkey REFERENCES media_file(id) ON DELETE CASCADE,
    stage VARCHAR(32) NOT NULL,
    source VARCHAR(8) NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    duration_ms INTEGER NOT NULL,
    outcome VARCHAR(16) NOT NULL,
    device VARCHAR(8),
    audio_seconds DOUBLE PRECISION,
    extra JSONB
);
-- Query: one file's stages in start order (the waterfall), keyset-paged.
CREATE INDEX IF NOT EXISTS ix_pipeline_stage_record_file_started
    ON pipeline_stage_record (file_id, started_at, id);
-- Query: every record of one pipeline run.
CREATE INDEX IF NOT EXISTS ix_pipeline_stage_record_task_id
    ON pipeline_stage_record (task_id);
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'ck_pipeline_stage_record_source') THEN
        ALTER TABLE pipeline_stage_record ADD CONSTRAINT ck_pipeline_stage_record_source
            CHECK (source IN ('python', 'engine'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'ck_pipeline_stage_record_outcome') THEN
        ALTER TABLE pipeline_stage_record ADD CONSTRAINT ck_pipeline_stage_record_outcome
            CHECK (outcome IN ('success', 'failure'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'ck_pipeline_stage_record_device') THEN
        ALTER TABLE pipeline_stage_record ADD CONSTRAINT ck_pipeline_stage_record_device
            CHECK (device IS NULL OR device IN ('cpu', 'gpu'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'ck_pipeline_stage_record_values') THEN
        ALTER TABLE pipeline_stage_record ADD CONSTRAINT ck_pipeline_stage_record_values
            CHECK (duration_ms >= 0 AND (audio_seconds IS NULL OR audio_seconds > 0)
                   AND (extra IS NULL OR jsonb_typeof(extra) = 'object'));
    END IF;
END $$;
"""

DOWNGRADE_SQL = "DROP TABLE IF EXISTS pipeline_stage_record;"


def upgrade() -> None:
    """Apply this revision."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Revert this revision."""
    op.execute(DOWNGRADE_SQL)
