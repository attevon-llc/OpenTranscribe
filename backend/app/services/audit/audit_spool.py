"""Record outcome audit events in the outbox and index them in the background.

``AuditLogger.log`` used to index every event into OpenSearch on the request thread, so a slow
OpenSearch made user requests slow. It now calls :func:`spool_event`: one INSERT into
``audit_outbox`` (the table ``services/audit_outbox`` relays), committed before ``log`` returns,
so the event is durable in PostgreSQL whatever OpenSearch is doing. The :class:`Drainer` thread
(woken by the spool, coalescing) then runs relay passes; the ``audit.outbox_relay`` beat task is
the backstop for anything it misses. See ``docs/design/audit_indexing_outbox_plan.md``.

The INSERT uses a small pool of its own, never the request's: a request thread already holding a
pooled connection must not wait for a second one from the same pool (SQLAlchemy "Connection
Pooling": a checkout waits ``pool_timeout`` when the pool is exhausted), and under overload the
request pool is exactly what is exhausted. Past that pool's short bounds, or on any database
error, :func:`spool_event` returns False and the caller indexes synchronously as before.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.orm import sessionmaker

from app.auth.audit import audit_logger
from app.core.config import settings
from app.core.constants.audit import AUDIT_OUTBOX_BATCH_SIZE
from app.core.constants.audit import AUDIT_SPOOL_BACKOFF_SECONDS
from app.core.constants.audit import AUDIT_SPOOL_CONNECT_TIMEOUT_SECONDS
from app.core.constants.audit import AUDIT_SPOOL_MAX_OVERFLOW
from app.core.constants.audit import AUDIT_SPOOL_POOL_SIZE
from app.core.constants.audit import AUDIT_SPOOL_SHUTDOWN_JOIN_SECONDS
from app.core.constants.audit import AUDIT_SPOOL_STATEMENT_TIMEOUT_MS
from app.core.constants.audit import AUDIT_SPOOL_TIMEOUT_SECONDS
from app.db.base import connect_args
from app.db.migration_connection import install_idle_in_transaction_timeout
from app.db.migration_connection import install_statement_timeout
from app.services.audit import audit_outbox
from app.services.audit.audit_outbox_queries import insert_event
from app.utils.uuid7 import uuid7

logger = logging.getLogger(__name__)

_engine_lock = threading.Lock()
_engine: Engine | None = None
#: ``time.monotonic()`` before which :func:`spool_event` does not try the database.
_unavailable_until = 0.0


def spool_engine_kwargs() -> dict[str, Any]:
    """``create_engine`` arguments of the spool's pool: small, and short on every wait."""
    return {
        # libpq's connect_timeout: ``pool_timeout`` bounds only the wait for a free pool slot,
        # not a new TCP connect, which would otherwise wait out the kernel's SYN retries.
        "connect_args": {**connect_args, "connect_timeout": AUDIT_SPOOL_CONNECT_TIMEOUT_SECONDS},
        "pool_pre_ping": True,
        "pool_recycle": 3600,
        "pool_size": AUDIT_SPOOL_POOL_SIZE,
        "max_overflow": AUDIT_SPOOL_MAX_OVERFLOW,
        "pool_timeout": AUDIT_SPOOL_TIMEOUT_SECONDS,
    }


def spool_engine() -> Engine:
    """Return the spool's engine, building it on first use.

    No connection is opened here; the pool connects on first checkout. A forked child starts
    without it (:func:`reset_after_fork`).
    """
    global _engine
    with _engine_lock:
        if _engine is None:
            _engine = create_engine(settings.DATABASE_URL, **spool_engine_kwargs())
            install_idle_in_transaction_timeout(_engine, settings.DB_IDLE_IN_TRANSACTION_TIMEOUT_MS)
            install_statement_timeout(_engine, AUDIT_SPOOL_STATEMENT_TIMEOUT_MS)
        return _engine


def reset_after_fork() -> None:
    """In a forked child: drop the parent's engine and drainer state.

    SQLAlchemy ("Using Connection Pools with Multiprocessing or os.fork()"): a connection must
    not be shared across processes, so the inherited engine is disposed with ``close=False``
    (the parent still owns its sockets) and the child builds its own on first use.
    """
    global _engine, _engine_lock, _unavailable_until
    _engine_lock = threading.Lock()
    if _engine is not None:
        _engine.dispose(close=False)
    _engine = None
    _unavailable_until = 0.0
    _drainer.reset_after_fork()


def spool_session() -> Session:
    """Open a session on the spool's own pool.

    A session on the spool's pool: what the drainer's relay passes use, so draining never
    competes with requests for the request pool.
    """
    return sessionmaker(autocommit=False, autoflush=False, bind=spool_engine())()


def spool_values(event: dict[str, Any]) -> dict[str, Any]:
    """The ``audit_outbox`` column values for ``event``.

    The payload is the event document as it will be indexed, made JSON-safe. ``line_written``
    is True: ``log`` writes the audit line at once, and the relay must not write it again.
    """
    payload = json.loads(json.dumps(event, default=str))
    return {
        "event_uuid": uuid7(),
        "event_type": str(payload["event_type"])[:100],
        "payload": payload,
        "line_written": True,
    }


def spool_event(event: dict[str, Any]) -> bool:
    """Commit ``event`` to the outbox and wake the drainer; False when it could not be written.

    Never raises: the caller's request must not fail because the audit pool is unavailable;
    it indexes the event synchronously instead (and the metric counts that).
    """
    global _unavailable_until
    if time.monotonic() < _unavailable_until:
        return False
    try:
        with spool_engine().begin() as connection:
            insert_event(connection, spool_values(event))
    except (SQLAlchemyError, OSError):
        _unavailable_until = time.monotonic() + AUDIT_SPOOL_BACKOFF_SECONDS
        logger.warning(
            "audit spool: could not record %s in the outbox; indexing it on the request instead",
            event.get("event_type"),
            exc_info=True,
        )
        return False
    try:
        _drainer.wake()
    except RuntimeError:
        # The row is committed; the beat task delivers it. A thread that cannot start (or
        # interpreter shutdown) must not fail the request that raised the event.
        logger.warning("audit spool: could not wake the drainer", exc_info=True)
    return True


class Drainer:
    """One daemon thread per process that runs relay passes when woken.

    Wakes coalesce: ``wake`` only sets an event, so a burst of events during a pass costs one
    more pass, nothing queues, and the caller never waits on the sink or the database. The
    thread starts on the first wake (and again after a fork, which does not carry threads
    over). Nothing here is the durable copy: a pass that fails, or a process that dies, leaves
    the rows pending for the next wake or the beat task.
    """

    def __init__(self, relay_pass: Callable[[], audit_outbox.RelayResult]) -> None:
        """Initialize the Drainer."""
        self._relay_pass = relay_pass
        self._lock = threading.Lock()
        self._woken = threading.Event()
        self._closed = False
        self.thread: threading.Thread | None = None

    def wake(self) -> None:
        """Ask for a relay pass. Never blocks on the sink or the database."""
        thread = self.thread
        if thread is None or not thread.is_alive():
            with self._lock:
                if self.thread is None or not self.thread.is_alive():
                    self.thread = threading.Thread(
                        target=self._run,
                        args=(self._woken,),
                        name="audit-outbox-drainer",
                        daemon=True,
                    )
                    self.thread.start()
        self._woken.set()

    def reset_after_fork(self) -> None:
        """Forget the parent's thread and lock state in a forked child."""
        self._lock = threading.Lock()
        self._woken = threading.Event()
        self.thread = None

    def close(self, join_timeout: float = 0) -> None:
        """Stop after the pass in flight; wait up to ``join_timeout`` seconds for it to end.

        A pass abandoned mid-flight leaves its rows leased until the lease lapses, so shutdown
        waits briefly for it.
        """
        self._closed = True
        self._woken.set()
        thread = self.thread
        if join_timeout and thread is not None and thread.is_alive():
            thread.join(join_timeout)

    def _run(self, woken: threading.Event) -> None:
        while True:
            woken.wait()
            if self._closed:
                return
            woken.clear()
            self._drain()

    def _drain(self) -> None:
        for _ in range(audit_outbox.MAX_PASSES_PER_RUN):
            if self._closed:
                return
            try:
                result = self._relay_pass()
            except Exception:  # the thread must outlive any one failed pass
                logger.error(
                    "audit drainer: relay pass failed; the rows stay pending for the beat task",
                    exc_info=True,
                )
                return
            if result.claimed < AUDIT_OUTBOX_BATCH_SIZE or result.retrying:
                return


_drainer = Drainer(lambda: audit_outbox.relay(session_factory=spool_session))
os.register_at_fork(after_in_child=reset_after_fork)


def shutdown() -> None:
    """Let the drainer finish the pass in flight (the API's lifespan end)."""
    _drainer.close(join_timeout=AUDIT_SPOOL_SHUTDOWN_JOIN_SECONDS)


def install() -> None:
    """Route ``audit_logger.log`` through the spool.

    Make ``audit_logger.log`` record events through :func:`spool_event`, and committed
    governance events wake the drainer instead of relaying inline. Idempotent. Does nothing
    while ``AUDIT_LOG_ASYNC_INDEXING`` is off (the unit suite), so no global hook outlives a
    test.

    Called at API startup only: that is where a user waits on an event. A process that never
    calls it (a Celery worker, a script) indexes synchronously, holding no spool connection.
    """
    if not settings.AUDIT_LOG_ASYNC_INDEXING:
        return
    audit_logger.async_recorder = spool_event
    audit_outbox.after_commit_wake = _drainer.wake
