"""Which engine of a fleet holds a job, so a reattach and a cancel reach it.

``JobsService.Submit`` with a ``job_id`` the engine already knows reattaches to that job
(``engine.proto``), and ``Cancel`` names a job by id; both only mean something on the engine
the job was submitted to. In a fleet the submit records ``engine_job:<job id>`` -> gRPC target
in Redis (``SET ... EX``, https://redis.io/docs/latest/commands/set/), for as long as a task
may come back to the job.

A Redis failure here is logged and treated as "not known": the reattach then goes to whichever
engine the dispatcher picks, which runs the job again. The result is the same job's result, so
the cost is duplicate work, never a wrong answer; failing the transcription instead would turn
a Redis blip into a lost job.
"""

from __future__ import annotations

import logging
from typing import Final

import redis

logger = logging.getLogger(__name__)

KEY_PREFIX: Final = "engine_job:"
#: As long as the engine task's own retry marker (``engine_deadline_retry``) lives.
TTL_S: Final = 24 * 3600


def _redis() -> redis.Redis:
    from app.core.redis import get_request_redis

    return get_request_redis()


def remember(job_id: str, target: str) -> None:
    """Record that ``job_id`` was submitted to ``target``."""
    if not job_id:
        return
    try:
        _redis().set(f"{KEY_PREFIX}{job_id}", target, ex=TTL_S)
    except redis.RedisError as exc:
        logger.warning("job %s: engine affinity not recorded (%s)", job_id, exc)


def holder(job_id: str) -> str | None:
    """The gRPC target ``job_id`` was submitted to, when known."""
    if not job_id:
        return None
    try:
        raw = _redis().get(f"{KEY_PREFIX}{job_id}")
    except redis.RedisError as exc:
        logger.warning("job %s: engine affinity unreadable (%s)", job_id, exc)
        return None
    if raw is None:
        return None
    return raw.decode() if isinstance(raw, bytes) else str(raw)
