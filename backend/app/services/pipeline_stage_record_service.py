"""Persisted stage records: collect them from a task's buffer and write them.

The flow (issue #1171):

1. ``stage_timing.record`` buffers one entry per Python stage run (``app/core/stage_records``).
2. :func:`persist_stage_records` runs from the task's timing flush: it takes the buffer in one
   atomic step (a second flush finds it empty), then writes every entry in one INSERT in its own
   short session. Redis is never touched with a session open.

Best-effort like the rest of the timing store: a failure is logged, never raised into a task.
"""

from __future__ import annotations

import logging
from datetime import UTC
from datetime import datetime
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.core import stage_records
from app.core.stage_records import StageRecord
from app.db.session_utils import session_scope
from app.services import pipeline_timing_queries as queries

logger = logging.getLogger(__name__)

#: Stages whose speed is a multiple of the audio's length, so a realtime factor means something.
#: ``audio_seconds`` is stored for these only; for ``queue`` or ``assemble`` it would be noise.
RTF_STAGES: frozenset[str] = frozenset({"vad", "asr", "diarization", "embed"})


def collect_stage_records(task_id: str) -> list[StageRecord]:
    """Take and clear the task's buffered records (atomic: a repeat call returns nothing)."""
    return stage_records.take(task_id)


def _rows(
    records: list[StageRecord], task_id: str, file_id: int, audio_seconds: float | None
) -> list[dict[str, Any]]:
    rows = []
    for rec in records:
        stage_audio = rec.audio_seconds
        if stage_audio is None and audio_seconds and rec.stage in RTF_STAGES:
            stage_audio = audio_seconds
        rows.append(
            {
                "task_id": task_id,
                "file_id": file_id,
                "stage": rec.stage,
                "source": rec.source,
                "started_at": datetime.fromtimestamp(rec.started_at, tz=UTC),
                "duration_ms": rec.duration_ms,
                "outcome": rec.outcome,
                "device": rec.device,
                "audio_seconds": stage_audio if stage_audio and stage_audio > 0 else None,
                "extra": rec.extra,
            }
        )
    return rows


def persist_stage_records(task_id: str, file_id: int) -> int:
    """Write the task's buffered stage records in one INSERT. Returns the rows written.

    Best-effort: a Redis or database failure is logged and returns 0. Records taken and not
    written are lost, which is the price of never writing one twice.
    """
    try:
        records = collect_stage_records(task_id)
    except (RedisError, OSError, ValueError, TypeError):
        logger.warning("Could not read stage records for %s", task_id, exc_info=True)
        return 0
    if not records:
        return 0
    try:
        with session_scope() as db:
            audio = queries.file_audio_seconds(db, file_id)
            rows = _rows(records, task_id, file_id, audio)
            queries.insert_stage_records(db, rows)
        return len(rows)
    except SQLAlchemyError:
        logger.warning(
            "Could not persist %d stage records for %s", len(records), task_id, exc_info=True
        )
        return 0
