"""Consume one engine job's event stream for a Celery task, with cancel and shutdown wired in.

``JobsService.Submit`` blocks between events, so the control flags cannot be read from the loop that
iterates it: a small watcher thread reads them every ``poll_s`` and acts on the stream.

* **Cancel.** The user's cancel flag (``transcription_cancel:{task_id}``) is forwarded as
  ``JobsService.Cancel`` within one poll. The engine ends the stream with ``cancelled``; if it does not
  within ``cancel_grace_s`` the stream is dropped here and the task still stands down.
* **Worker shutdown.** The stream is detached (the engine keeps the job) and the task is
  requeued; the redelivery submits the same ``job_id`` and reattaches (contract: ``JobsService.Submit``).
* **Any other early end** (an exception on this side, a broken stream, a typed engine failure):
  ``JobsService.Cancel`` is sent, so a job nobody follows any more does not keep its GPU lease.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from app.core.constants.engine_roles import ENGINE_CANCEL_GRACE_S
from app.core.constants.engine_roles import ENGINE_CONTROL_POLL_S
from app.core.task_cancellation import TranscriptionCancelledError
from app.core.task_cancellation import cancel_requested
from app.core.worker_shutdown import TranscriptionAbortedError
from app.core.worker_shutdown import shutdown_requested
from app.engine_client.errors import EngineCancelledError
from app.engine_client.errors import EngineUnavailableError

if TYPE_CHECKING:
    from app.engine_client._gen import engine_pb2 as pb
    from app.engine_client.client import EngineClient
    from app.engine_client.client import SubmitStream
    from app.engine_client.progress import ProgressThrottle

logger = logging.getLogger(__name__)


class _Watcher(threading.Thread):
    """Reads the cancel and shutdown flags while the stream is open."""

    def __init__(
        self,
        client: EngineClient,
        stream: SubmitStream,
        job_id: str,
        task_id: str,
        *,
        poll_s: float,
        cancel_grace_s: float,
        cancelled: Callable[[str], bool],
        shutting_down: Callable[[], bool],
    ) -> None:
        super().__init__(name=f"engine-watch-{task_id[:8]}", daemon=True)
        self._client, self._stream = client, stream
        self._job_id, self._task_id = job_id, task_id
        self._poll_s, self._grace_s = poll_s, cancel_grace_s
        self._cancelled, self._shutting_down = cancelled, shutting_down
        self._halt = threading.Event()
        self.cancel_forwarded = False
        self.detached_for_shutdown = False

    def stop(self) -> None:
        self._halt.set()

    def run(self) -> None:
        cancel_deadline: float | None = None
        while not self._halt.wait(self._poll_s):
            if cancel_deadline is None and self._cancelled(self._task_id):
                self.cancel_forwarded = True
                cancel_deadline = time.monotonic() + self._grace_s
                self._forward_cancel()
            elif cancel_deadline is not None and time.monotonic() >= cancel_deadline:
                logger.warning(
                    "engine did not end job %s after Cancel; dropping the stream", self._job_id
                )
                self._stream.cancel()
                return
            elif cancel_deadline is None and self._shutting_down():
                self.detached_for_shutdown = True
                self._stream.cancel()
                return

    def _forward_cancel(self) -> None:
        try:
            self._client.cancel(self._job_id)
        except Exception:  # boundary: the grace timer still ends the stream
            logger.warning("JobsService.Cancel for %s failed", self._job_id, exc_info=True)


def _cancel_left_behind(client: EngineClient, job_id: str) -> None:
    """Cancel a job this task stopped following for any reason but a worker shutdown.

    Without it, a failure on this side (a progress write, a broken stream) failed the file while
    the engine job kept running and held its GPU lease. Cancelling a job the engine already ended
    is harmless; a failed cancel is logged, the task's own outcome is not changed by it.
    """
    try:
        client.cancel(job_id)
    except Exception:  # boundary: the caller's exception, or its result, must win
        logger.warning(
            "JobsService.Cancel for %s after the stream ended early failed", job_id, exc_info=True
        )


def consume_job(
    client: EngineClient,
    request: pb.SubmitRequest,
    *,
    task_id: str,
    throttle: ProgressThrottle,
    timeout_s: float,
    poll_s: float = ENGINE_CONTROL_POLL_S,
    cancel_grace_s: float = ENGINE_CANCEL_GRACE_S,
    cancelled: Callable[[str], bool] = cancel_requested,
    shutting_down: Callable[[], bool] = shutdown_requested,
) -> pb.JobResult:
    """Run the job to its terminal event and return its result.

    Raises:
        TranscriptionCancelledError: The user cancelled (the engine ended the job, or the
            grace period passed).
        TranscriptionAbortedError: The worker is shutting down; the job keeps running in the
            engine and a redelivery reattaches.
        EngineError: A typed engine failure (see ``engine_client.errors``).
    """
    stream = client.submit(request, timeout_s=timeout_s)
    watcher = _Watcher(
        client,
        stream,
        request.job_id,
        task_id,
        poll_s=poll_s,
        cancel_grace_s=cancel_grace_s,
        cancelled=cancelled,
        shutting_down=shutting_down,
    )
    watcher.start()
    ended = False
    try:
        for event in stream:
            kind = event.WhichOneof("kind")
            if kind == "progress":
                throttle.on_progress(event.progress)
            elif kind == "result":
                ended = True
                return event.result
            elif kind == "cancelled":
                ended = True
                raise TranscriptionCancelledError("cancelled by user; the engine ended the job")
    except EngineCancelledError as detached:
        if watcher.cancel_forwarded:
            raise TranscriptionCancelledError("cancelled by user") from detached
        if watcher.detached_for_shutdown:
            raise TranscriptionAbortedError(
                "worker shutting down; engine job keeps running"
            ) from detached
        raise
    finally:
        watcher.stop()
        watcher.join(timeout=poll_s + 1)
        if not (ended or watcher.cancel_forwarded or watcher.detached_for_shutdown):
            _cancel_left_behind(client, request.job_id)
    raise EngineUnavailableError(
        "the engine's stream ended without a terminal event", status="UNAVAILABLE"
    )
