"""The heartbeat that tells a stalled tenant move from a slow one (#978 SM-C).

Every step of a move (a batch, the finalize, a rollback) touches ``tenant_move:alive:{run}`` with a
short TTL. The hourly maintenance acts on a move that holds the slot but whose key has expired:
the worker that was driving it is gone (a restart, an OOM), and every step is idempotent, so
re-driving is safe. A key that is present means "someone is working": nothing is re-dispatched,
so a long copy is never doubled.
"""

from __future__ import annotations

from app.core.redis import get_request_redis

#: Longer than the longest single step's gap (a batch of 25 files embeds in seconds to minutes).
ALIVE_SECONDS = 900

_KEY = "tenant_move:alive:{run_id}"


def touch(run_id: str) -> None:
    """Record that the move made progress just now."""
    get_request_redis().set(_KEY.format(run_id=run_id), "1", ex=ALIVE_SECONDS)


def alive(run_id: str) -> bool:
    """Whether the move made progress within the last :data:`ALIVE_SECONDS`."""
    return bool(get_request_redis().exists(_KEY.format(run_id=run_id)))


def clear(run_id: str) -> None:
    """Forget the heartbeat of a move that ended."""
    get_request_redis().delete(_KEY.format(run_id=run_id))


_STOP_KEY = "tenant_move:stop:{run_id}"
_STOP_SECONDS = 86400


def request_stop(run_id: str) -> None:
    """Ask the move's batches to stand down (a cancel sets it BEFORE it removes the copy)."""
    get_request_redis().set(_STOP_KEY.format(run_id=run_id), "1", ex=_STOP_SECONDS)


def stop_requested(run_id: str) -> bool:
    """Whether a cancel is under way: a batch that sees it writes nothing more."""
    return bool(get_request_redis().exists(_STOP_KEY.format(run_id=run_id)))
