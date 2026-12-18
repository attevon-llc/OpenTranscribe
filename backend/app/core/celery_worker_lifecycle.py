"""Worker process lifecycle hooks: fork init and the database-role check.

Wired to celery's signals by ``connect_signals()``, which ``core/celery.py`` calls at the
point in its registration order where these receivers originally sat. Receivers that need a
service live in the tasks layer, beside the tasks they serve, and connect themselves when
celery imports the ``include=`` modules (which beat and the workers do before ``beat_init``
and ``worker_ready``): the watch-source FS-event supervisor in
``tasks/watch_sources/watch_source_tasks.py``, the redaction detector probe in
``tasks/redaction/redaction_task.py``. This module is in core, below ``app.services``.

Nothing here may import ``celery_app``: this module is imported by ``core/celery.py``.
"""

import logging
import os

logger = logging.getLogger(__name__)


def connect_signals() -> None:
    """Connect the lifecycle receivers to celery's signals."""
    from celery import signals

    signals.worker_process_init.connect(init_worker_process)
    signals.worker_init.connect(verify_database_role)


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

    logger.info(
        "Celery fork init finished (pid=%s, elapsed=%.3fs)", pid, time.monotonic() - started
    )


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
