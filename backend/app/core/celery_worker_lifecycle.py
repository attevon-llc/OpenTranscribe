"""Worker process lifecycle hooks: fork init, database-role check, model preload.

Wired to celery's signals by ``connect_signals()``, which ``core/celery.py`` calls at the
point in its registration order where these receivers originally sat (``worker_ready``
receivers run in connection order: the inert-recycling warning, then ``preload_models``,
then the metrics listener).

Nothing here may import ``celery_app``: this module is imported by ``core/celery.py``.
"""

import logging
import os

from app.core.env import env_bool
from app.core.tracing import setup_tracing
from app.core.tracing import shutdown_tracing

TRACING_SERVICE_NAME = "opentranscribe-worker"

logger = logging.getLogger(__name__)


def connect_signals() -> None:
    """Connect the lifecycle receivers to celery's signals."""
    from celery import signals

    signals.beat_init.connect(start_watch_source_fs_events)
    signals.worker_process_init.connect(init_worker_process)
    signals.worker_init.connect(verify_database_role)
    signals.worker_init.connect(init_pool_tracing)
    signals.worker_process_shutdown.connect(flush_tracing)
    signals.worker_shutdown.connect(flush_tracing)
    signals.worker_ready.connect(preload_models)


# The watch-source FS-event layer needs a long-lived process, and beat is the
# one service that is single-instance by design — running two would double every
# scheduled task, so nobody scales it. Starting it here (and NOT on the workers)
# gives exactly one observer set per deployment. It never raises: any failure
# logs and leaves the every-minute `watch_source.scan_all` poll as the sole
# mechanism, which is the pre-#294 behaviour.
def start_watch_source_fs_events(**kwargs: object) -> None:
    """Start the watchdog-based watch-source observer inside celery-beat."""
    try:
        from app.services.watch_sources.fs_events import start_supervisor

        start_supervisor()
    except Exception as e:  # beat must start regardless
        logger.error(f"Watch-source FS-event supervisor could not be started: {e}", exc_info=True)


# Signal handlers for proper database connection management
def init_worker_process(**kwargs: object) -> None:
    """Initialize a forked prefork child: publish the HF token, drop inherited DB sockets.

    ⚠️ **Everything in this function runs against a hard kill timer** (issue #631).
    ``worker_process_init`` fires inside the forked child from
    ``billiard.pool.Worker.after_fork()``, which runs *before*
    ``on_loop_start()`` puts the ``WORKER_UP`` message on the out-queue. The parent armed
    ``asynpool.verify_process_alive`` at fork time; if UP does not arrive within
    ``worker_proc_alive_timeout`` the child is ``SIGKILL``ed and a replacement is forked,
    which then runs this same function. Anything slow here is therefore not "a slow
    start" — it is an unbounded fork/kill loop that consumes no tasks and cannot recover
    on its own.

    So: **no network calls, no locks, no model loads, no unbounded I/O in here.** The two
    steps below are a dict write and a connection-pool reset, both microseconds.
    """
    import time

    started = time.monotonic()
    pid = os.getpid()
    # Issue #631: an entry line with no matching "finished" line, repeating, identifies
    # a stuck fork initializer directly from the container logs. Reconstructing that
    # from `asynpool`'s SIGKILL lines alone took an after-the-fact investigation.
    logger.info("Celery fork init started (pid=%s)", pid)

    from app.db.base import engine

    # close=False: the inherited connections share their sockets with the parent, and
    # closing one here sends the server a Terminate that ends the PARENT's session.
    # SQLAlchemy docs, "Using Connection Pools with Multiprocessing or os.fork()".
    engine.dispose(close=False)

    # The batch processor's thread must start after the fork (OpenTelemetry Celery docs).
    setup_tracing(TRACING_SERVICE_NAME)

    logger.info(
        "Celery fork init finished (pid=%s, elapsed=%.3fs)", pid, time.monotonic() - started
    )


def init_pool_tracing(sender: object = None, **kwargs: object) -> None:
    """Set tracing up in a worker whose pool never forks (``threads``, ``solo``).

    ``worker_process_init`` fires only in prefork children, so the gpu, redaction and
    gpu-scale workers (``--pool=threads``) would never trace. A prefork main process must
    not do it here: its exporter thread would not survive the fork. At ``worker_init`` the
    sender's ``pool_cls`` is still the name the operator passed.
    """
    pool = str(getattr(sender, "pool_cls", ""))
    if "thread" in pool or "solo" in pool:
        setup_tracing(TRACING_SERVICE_NAME)


def flush_tracing(**kwargs: object) -> None:
    """Flush the batch processor before a worker (or a prefork child) exits."""
    shutdown_tracing()


def verify_database_role(**kwargs: object) -> None:
    """Refuse to start a worker whose database role defeats the requested role split.

    Runs once in the main process (``worker_init``), not in the forked children, so it is
    outside the ``worker_process_init`` kill timer. A worker started with an old ``.env``
    would otherwise silently keep running as the table owner.
    """
    from app.db.base import engine
    from app.db.role_check import enforce_runtime_role

    try:
        enforce_runtime_role(engine)
    except RuntimeError as e:
        logger.critical("Audit record protection requested but not effective: %s", e)
        raise SystemExit(1) from e
    finally:
        engine.dispose()


def preload_models(**kwargs: object) -> None:
    """Preload AI models at worker startup.

    ⚠️ This runs on ``worker_ready``, in the **MainProcess main thread** — the thread that
    also runs celery's event loop, and therefore ``asynpool.verify_process_alive``. A model
    call that stalls here does not merely delay startup: it freezes the loop, so a forked
    child that never signals UP is neither SIGKILLed nor logged, and the respawn-storm
    signature (``Timed out waiting for UP message``) does not appear at all. Every call
    below must be bounded. See ``init_worker_process`` for the fork side of issue #631.

    No Celery worker loads a model: transcription, speaker detection and redaction run in
    ``ot-engine``.
    """
    # Content redaction runs in the engine (Text.DetectPii, Text.Classify); nothing loads here.
    # The dedicated celery-redaction worker (PRELOAD_REDACTION_MODELS=true) asks the engine once
    # whether it serves the detectors, so an outage is logged at worker start, not mid-scan.
    if env_bool("PRELOAD_REDACTION_MODELS", False):
        try:
            from app.core.config import settings
            from app.services.redaction.detector_probe import probe_detectors

            probe_detectors(use_gliner=settings.REDACTION_PII_USE_GLINER)
        except Exception as e:  # an operator signal; every scan fails closed on its own
            logger.warning(f"Redaction detector probe failed: {e}", exc_info=True)
