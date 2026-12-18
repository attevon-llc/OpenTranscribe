"""The worker-shutdown flag the cooperative stand-down checkpoints read (issues #782, #809).

``./opentr.sh stop`` sends a worker a warm shutdown; a long stage (an engine job stream, the
CPU Whisper decode) must stand down on its own, because celery's warm shutdown waits for the
running task to RETURN. ``core/celery.py`` wires ``worker_shutting_down`` to
:func:`mark_shutting_down`; the checkpoints call :func:`raise_if_shutting_down` (or read
:func:`shutdown_requested`) and the task layer requeues the interrupted stage.

Kept separate from ``app.core.celery`` so it is unit-testable without importing celery.
"""

from __future__ import annotations

import logging
import threading

logger = logging.getLogger(__name__)

#: Set by ``mark_shutting_down()`` (the ``worker_shutting_down`` signal, BEFORE the drain).
#: :func:`raise_if_shutting_down` (every stage checkpoint plus the decode loop) and
#: :func:`shutdown_requested` (the engine job stream's poll) both read it.
_SHUTDOWN = threading.Event()


def mark_shutting_down() -> None:
    """Arm the shutdown flag.

    Wired to ``worker_shutting_down`` — fires **before** the task pool has drained, while a task
    may still be running.

    Must do NOTHING else: the stages themselves stand down at their next checkpoint.
    """
    _SHUTDOWN.set()
    logger.info("worker shutdown: signalled (worker_shutting_down)")


def shutdown_requested() -> bool:
    """Whether a shutdown signal has been received.

    Read-only. The caller is the engine job stream (``engine_client/stream.py``), which
    polls it while a job runs. Prefer :func:`raise_if_shutting_down` when you want to stand
    down; this exists for the cases that must degrade rather than raise.
    """
    return _SHUTDOWN.is_set()


class TranscriptionAbortedError(Exception):
    """A long-running stage stood down because the worker is shutting down.

    Issue #809. Raised by a cooperative-abort checkpoint, never by a failure: the work was
    not attempted-and-broken, it was *interrupted*, and the caller is expected to requeue
    it rather than mark the file errored.

    Deliberately a plain exception rather than ``celery.exceptions.Reject``. The
    transcription engine must stay importable on a CPU-only worker and in a bare pytest
    process, so it cannot depend on celery; the TASK layer is what translates this into
    ``Reject(requeue=True)``. Keeping the translation at that boundary is also what makes
    the abort testable without a broker.
    """


def raise_if_shutting_down(where: str) -> None:
    """Cooperative-abort checkpoint. Call at a bounded point in a long loop.

    Issue #809, and the reason it cannot be solved with more signal wiring: celery's warm
    shutdown of a ``--pool=threads`` worker calls ``executor.shutdown(wait=True)``, which
    blocks until the running task RETURNS. No handler can preempt a decode already in
    flight — so the task has to stand down on its own.

    ``where`` names the checkpoint in the log, so an abort says which stage stood down
    rather than only that one did.

    Raises:
        TranscriptionAbortedError: if a shutdown signal has already been received.
    """
    if _SHUTDOWN.is_set():
        logger.info("cooperative abort at %s — worker is shutting down", where)
        raise TranscriptionAbortedError(f"worker shutting down; stood down at {where}")
