"""The per-task buffer behind persisted stage records (issue #1171).

``stage_timing.record`` appends one JSON entry per finished stage to a capped Redis list,
``stage_records:{task_id}``, with the TTL of the benchmark timing hash. The task's timing flush
(``app/services/transcription/pipeline_stage_record_service``) takes the list once and inserts every entry
in one statement. Taking is one ``MULTI``/``EXEC`` (``LRANGE`` then ``DEL``), so two flushes of
one task never both see an entry: a second flush finds nothing.

Redis is the buffer because a stage runs in a different Celery task from the flush, often on a
different worker, and a per-stage INSERT would put a database write on every stage's exit.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from dataclasses import dataclass
from typing import Any

from app.core.redis import get_redis

#: Entries kept per task: nine Python stages plus nine engine stages, with room for retries.
MAX_ENTRIES = 200
#: Matches ``app.utils.benchmark_timing.BENCHMARK_HASH_TTL_SECONDS``.
TTL_SECONDS = 24 * 60 * 60


@dataclass(frozen=True)
class StageRecord:
    """One stage run, before it has a row. ``started_at`` is epoch seconds."""

    stage: str
    source: str
    started_at: float
    duration_ms: int
    outcome: str
    device: str | None = None
    audio_seconds: float | None = None
    extra: dict[str, Any] | None = None


def _key(task_id: str) -> str:
    return f"stage_records:{task_id}"


def push(task_id: str, records: list[StageRecord]) -> None:
    """Append ``records`` to the task's buffer, keeping at most :data:`MAX_ENTRIES`."""
    if not records:
        return
    key = _key(task_id)
    pipe = get_redis().pipeline(transaction=True)
    pipe.rpush(key, *(json.dumps(asdict(r), separators=(",", ":")) for r in records))
    pipe.ltrim(key, -MAX_ENTRIES, -1)
    pipe.expire(key, TTL_SECONDS)
    pipe.execute()


def take(task_id: str) -> list[StageRecord]:
    """Remove and return every buffered record of the task, oldest first."""
    key = _key(task_id)
    pipe = get_redis().pipeline(transaction=True)
    pipe.lrange(key, 0, -1)
    pipe.delete(key)
    raw, _deleted = pipe.execute()
    return [StageRecord(**json.loads(item)) for item in raw]
