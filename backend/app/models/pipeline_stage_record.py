"""One persisted run of one pipeline stage (issue #1171).

``file_pipeline_timing`` keeps one wide row per task of epoch markers; this table keeps one
narrow row per *stage run*, so a file's stages can be laid out as a waterfall, a stage's
realtime factor compared across runs, and the engine's own stage timings stored beside the
Python stages (``source``). Rows are written in one batch when a task's timing is flushed
(``app/services/transcription/pipeline_stage_record_service``), never one INSERT per stage.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger
from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import Float
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from app.db.base import Base

#: Who measured the stage. v478 holds a frozen copy in its CHECK; a test compares them.
SOURCES: tuple[str, ...] = ("python", "engine")
#: The ``app.core.stage_timing`` outcome set.
OUTCOMES: tuple[str, ...] = ("success", "failure")
DEVICES: tuple[str, ...] = ("cpu", "gpu")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


class PipelineStageRecord(Base):
    """A stage run: when it started, how long it took, how it ended, on what device."""

    __tablename__ = "pipeline_stage_record"
    __table_args__ = (
        CheckConstraint(_in("source", SOURCES), name="ck_pipeline_stage_record_source"),
        CheckConstraint(_in("outcome", OUTCOMES), name="ck_pipeline_stage_record_outcome"),
        CheckConstraint(
            "device IS NULL OR " + _in("device", DEVICES), name="ck_pipeline_stage_record_device"
        ),
        CheckConstraint(
            "duration_ms >= 0 AND (audio_seconds IS NULL OR audio_seconds > 0) "
            "AND (extra IS NULL OR jsonb_typeof(extra) = 'object')",
            name="ck_pipeline_stage_record_values",
        ),
        # The waterfall: one file's stages in start order, keyset-paged on (started_at, id).
        Index("ix_pipeline_stage_record_file_started", "file_id", "started_at", "id"),
        # The flush's idempotence and "every record of one task".
        Index("ix_pipeline_stage_record_task_id", "task_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    uuid: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, nullable=False, default=uuid_pkg.uuid4
    )
    #: The Celery task id of the pipeline run (the engine's ``job_id``).
    task_id: Mapped[str] = mapped_column(String(64), nullable=False)
    file_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("media_file.id", ondelete="CASCADE"), nullable=False
    )
    #: A name of ``app.core.stage_timing.RECORD_STAGES``.
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    source: Mapped[str] = mapped_column(String(8), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    device: Mapped[str | None] = mapped_column(String(8), nullable=True)
    #: Audio the stage processed; realtime factor is ``audio_seconds / (duration_ms / 1000)``,
    #: computed in the query, never stored.
    audio_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    #: ``transfer{...}`` and ``decode{...}`` of an engine stage, ``batch_size``, engine version.
    extra: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
