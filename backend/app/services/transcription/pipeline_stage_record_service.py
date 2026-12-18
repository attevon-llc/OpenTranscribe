"""Persisted stage records: collect them from a task's buffer, write them, map the engine's.

The flow (issue #1171):

1. ``stage_timing.record`` buffers one entry per Python stage run (``app/core/stage_records``);
   :func:`record_engine_timings` buffers the engine's, from a job result's ``stage_timings``.
2. :func:`persist_stage_records` runs from the task's timing flush: it takes the buffer in one
   atomic step (a second flush finds it empty), then writes every entry in one INSERT in its own
   short session. Redis is never touched with a session open.

Best-effort like the rest of the timing store: a failure is logged, never raised into a task.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from datetime import UTC
from datetime import datetime
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.core import stage_records
from app.core.stage_records import StageRecord
from app.core.stage_timing import ENGINE_STAGES
from app.core.stage_timing import record_stage_label
from app.db.session_utils import session_scope
from app.services.transcription import pipeline_timing_queries as queries

logger = logging.getLogger(__name__)

#: Stages whose speed is a multiple of the audio's length, so a realtime factor means something.
#: ``audio_seconds`` is stored for these only; for ``queue`` or ``assemble`` it would be noise.
RTF_STAGES: frozenset[str] = frozenset({"vad", "asr", "diarization", "embed"})

#: The engine's device per stage: the models run on the GPU, the rest on the CPU. ``queue`` is
#: waiting and ``vad`` has no fixed device (Silero runs on the CPU unless a profile says otherwise).
_ENGINE_DEVICE: Mapping[str, str] = {
    "fetch": "cpu",
    "decode": "cpu",
    "asr": "gpu",
    "diarization": "gpu",
    "embed": "gpu",
    "assemble": "cpu",
    "redact": "cpu",
}
#: The stages that own the job's device copies, in the order the transfer figures are attributed.
_TRANSFER_STAGES = ("diarization", "asr", "embed")


def _finite_non_negative(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _figures(block: Any) -> dict[str, Any]:
    """The integer and float entries of an engine ``transfer`` or ``decode`` block."""
    if not isinstance(block, Mapping):
        return {}
    return {
        k: v
        for k, v in block.items()
        if isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)
    }


def engine_stage_records(
    stage_timings: Mapping[str, Any],
    audio_seconds: float | None,
    *,
    started_at: float,
    engine_version: str | None = None,
    provenance: Mapping[str, str] | None = None,
) -> list[StageRecord]:
    """Turn an engine job's ``stage_timings`` into records with ``source = "engine"``.

    Args:
        stage_timings: The ``StageTimings`` message as a mapping: ``seconds`` (stage name to
            seconds), and optionally ``transfer`` and ``decode`` figures.
        audio_seconds: The job's audio length; kept on the stages in :data:`RTF_STAGES`.
        started_at: Epoch seconds the job started. The engine reports durations only, and its
            stages overlap, so every record starts here; order in a waterfall is then by id.
        engine_version: Stored in ``extra`` when known.
        provenance: What produced the result (``asr_provider``, ``kernel_tier``, the math
            modes, the routing reason). Stored once, in ``extra["provenance"]`` of the ``asr``
            record (the first one when there is no ASR stage), so a stage's own record says
            which build and which math ran it.

    Returns:
        One record per reported stage, in the engine's stage order; an unknown stage name is
        stored as ``other`` and a negative or non-finite duration is dropped. ``decode`` figures
        go on the ``decode`` record. ``transfer`` figures are per job, not per stage: they go on
        the device stage that did most of the work (``extra["scope"] == "job"`` says so).
    """
    seconds = stage_timings.get("seconds")
    if not isinstance(seconds, Mapping):
        return []
    durations = {
        name: value
        for name, raw in seconds.items()
        if (value := _finite_non_negative(raw)) is not None
    }
    order = {name: i for i, name in enumerate(ENGINE_STAGES)}
    names = sorted(durations, key=lambda n: (order.get(n, len(order)), n))
    transfer = _figures(stage_timings.get("transfer"))
    decode = _figures(stage_timings.get("decode"))
    owner = max(
        (n for n in _TRANSFER_STAGES if n in durations), key=durations.__getitem__, default=None
    )
    provenance_owner = "asr" if "asr" in durations else (names[0] if names else None)
    records = []
    for name in names:
        extra: dict[str, Any] = {}
        if name == "decode" and decode:
            extra["decode"] = decode
        if name == owner and transfer:
            extra["transfer"] = transfer
            extra["scope"] = "job"
        if engine_version:
            extra["engine_version"] = engine_version
        if provenance and name == provenance_owner:
            extra["provenance"] = dict(provenance)
        label = record_stage_label(name)
        rtf = audio_seconds if audio_seconds and name in RTF_STAGES else None
        records.append(
            StageRecord(
                stage=label,
                source="engine",
                started_at=started_at,
                duration_ms=round(durations[name] * 1000),
                outcome="success",
                device=_ENGINE_DEVICE.get(name),
                audio_seconds=rtf,
                extra=extra or None,
            )
        )
    return records


def record_engine_timings(
    task_id: str | None,
    stage_timings: Mapping[str, Any] | None,
    audio_seconds: float | None,
    *,
    started_at: float,
    engine_version: str | None = None,
    provenance: Mapping[str, str] | None = None,
) -> None:
    """Buffer an engine job's stage records for the task's flush. Never raises."""
    if not task_id or not stage_timings:
        return
    try:
        records = engine_stage_records(
            stage_timings,
            audio_seconds,
            started_at=started_at,
            engine_version=engine_version,
            provenance=provenance,
        )
        stage_records.push(task_id, records)
    except (RedisError, OSError, ValueError, TypeError) as exc:
        logger.warning("Could not buffer engine stage records for %s: %s", task_id, exc)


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
