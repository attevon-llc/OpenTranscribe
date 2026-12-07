"""Where an uploaded transcript waits between the request and the worker that imports it.

The route has already validated the file; the bytes (bounded by ``TRANSCRIPT_IMPORT_MAX_BYTES``)
go to a Redis key with a TTL and the task takes them from there, so neither the broker message
nor the request thread carries them. The task reads without deleting and discards at the end,
so a Celery retry still finds them; the TTL covers a task that never ran.

Every call uses the bounded client (``get_request_redis``): ``stage`` and ``discard`` run in the
request, and a Redis that stops answering must fail the worker's read too, not hold it.

Not a store of record: a transcript that expired before its worker ran is reported to the
owner and must be imported again.
"""

from __future__ import annotations

from app.core.redis import get_request_redis

#: Long enough for a worker backlog, short enough that an abandoned upload does not linger.
STAGING_TTL_SECONDS = 3600

_PREFIX = "transcript_import:src:"


def _key(import_uuid: str) -> str:
    return f"{_PREFIX}{import_uuid}"


def stage(import_uuid: str, data: bytes) -> None:
    """Hold ``data`` for the worker.

    Raises:
        redis.exceptions.RedisError: Redis did not take it (the route answers 503).
    """
    get_request_redis().set(_key(import_uuid), data, ex=STAGING_TTL_SECONDS)


def read(import_uuid: str) -> bytes | None:
    """The staged bytes, or ``None`` when they expired or were already discarded."""
    value = get_request_redis().get(_key(import_uuid))
    if value is None:
        return None
    return value if isinstance(value, bytes) else str(value).encode("utf-8")


def discard(import_uuid: str) -> None:
    """Drop the staged bytes (the import finished, or can never finish)."""
    get_request_redis().delete(_key(import_uuid))
