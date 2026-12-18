"""The latest progress frame of a processing file, kept in Redis.

The engine path writes ``Task.progress`` to the database only at coarse points (0.22 for
the whole engine job) so there is no write per update. The live value reaches a browser
as a ``transcription_status`` websocket frame, which a page opened or reloaded mid-job
never sees until the next one. This module stores the latest frame under one key per
file and hands it back to the file detail and gallery reads, so the first paint is
current.

* Key ``file_progress:{file_id}``: a small JSON object ``{percentage, step, stage,
  updated_at}``, expiring after :data:`TTL_SECONDS` so a dead job does not linger.
* Written where the frame is published (``send_progress_notification``), dropped by the
  completion and error notifications, read only for
  files whose status is processing, one ``MGET`` per gallery page.
* Never fails the caller: a Redis error is logged and reads as "no value", so the
  response falls back to the database figure.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterable
from typing import Any
from typing import Final

from redis.exceptions import RedisError

from app.core.redis import get_request_redis

logger = logging.getLogger(__name__)

#: A job that stops sending frames drops out after this long.
TTL_SECONDS: Final = 300
#: A stored frame older than this is ignored even if the key has not expired yet.
MAX_AGE_SECONDS: Final = TTL_SECONDS


def _key(file_id: int) -> str:
    return f"file_progress:{file_id}"


def store_frame(file_id: int, percentage: int, step: str, stage: str | None) -> None:
    """Remember the latest frame of ``file_id``; a Redis error is logged, never raised."""
    payload = {
        "percentage": percentage,
        "step": step,
        "stage": stage,
        "updated_at": time.time(),
    }
    try:
        get_request_redis().set(_key(file_id), json.dumps(payload), ex=TTL_SECONDS)
    except RedisError:
        logger.warning("Could not store progress frame for file %s", file_id, exc_info=True)


def clear_frame(file_id: int) -> None:
    """Forget the frame of ``file_id`` once its run ends (done or failed).

    Without this a reprocess within :data:`TTL_SECONDS` serves the previous run's last frame
    (say 95%) until the new run publishes its first. Never raises.
    """
    try:
        get_request_redis().delete(_key(file_id))
    except RedisError:
        logger.warning("Could not clear progress frame for file %s", file_id, exc_info=True)


def _parse(raw: Any, now: float) -> dict[str, Any] | None:
    if raw is None:
        return None
    try:
        frame = json.loads(raw)
        percentage = int(frame["percentage"])
        updated_at = float(frame["updated_at"])
    except (ValueError, KeyError, TypeError):
        return None
    if now - updated_at > MAX_AGE_SECONDS:
        return None
    return {"percentage": percentage, "step": frame.get("step"), "stage": frame.get("stage")}


def load_frames(file_ids: Iterable[int]) -> dict[int, dict[str, Any]]:
    """The live frames of ``file_ids`` in one ``MGET``; files with none are absent.

    A Redis error returns an empty mapping, so callers keep the database value.
    """
    ids = list(dict.fromkeys(file_ids))
    if not ids:
        return {}
    try:
        values = get_request_redis().mget([_key(i) for i in ids])
    except RedisError:
        logger.warning("Could not read progress frames for %d files", len(ids), exc_info=True)
        return {}
    now = time.time()
    frames = ((i, _parse(raw, now)) for i, raw in zip(ids, values, strict=True))
    return {i: frame for i, frame in frames if frame is not None}


def attach_live_progress(pairs: Iterable[tuple[Any, Any]]) -> None:
    """Fill ``progress``/``progress_step`` on response models from the live frames.

    Args:
        pairs: ``(db_file, response)`` for each file served. Only files whose status is
            processing are looked up, in one ``MGET`` for the whole page.
    """
    from app.models.media import FileStatus

    processing = [(f, r) for f, r in pairs if f.status == FileStatus.PROCESSING]
    frames = load_frames(f.id for f, _ in processing)
    for db_file, response in processing:
        frame = frames.get(db_file.id)
        if frame is not None:
            response.progress = frame["percentage"]
            response.progress_step = frame["step"]
