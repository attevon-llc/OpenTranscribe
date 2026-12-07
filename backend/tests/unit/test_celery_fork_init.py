"""What runs inside a forked Celery prefork child, and what must never (issue #631).

``worker_process_init`` fires from ``billiard.pool.Worker.after_fork()``, which runs
**before** ``on_loop_start()`` puts ``WORKER_UP`` on the out-queue. The parent armed
``celery.concurrency.asynpool.verify_process_alive`` at fork time and ``os.kill(pid, 9)``s
any child that misses ``worker_proc_alive_timeout``. The replacement child then runs the
same initializer and is killed too — a fork/SIGKILL loop that accepts zero tasks and ends
only when whatever was slow stops being slow.

Observed in production on ``cpu-processor``: 69,231 kills over 10h46m, zero tasks
consumed, then a spontaneous recovery. The initializer's only slow step was
``huggingface_hub.login()``, whose ``whoami()`` round trip goes out through ``requests``
with **no** ``timeout=`` — against a 4.0s budget that nothing overrode.

These tests pin both halves of the fix: the initializer performs no Hub network call, and
the budget it runs against is no longer celery's bare default.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

import pytest
from celery.concurrency.asynpool import PROC_ALIVE_TIMEOUT

from app.core.celery import celery_app
from app.core.celery_worker_lifecycle import init_worker_process

_REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _clean_hf_env(monkeypatch):
    """Start every test from a known HuggingFace environment."""
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.delenv("HUGGING_FACE_HUB_TOKEN", raising=False)


@pytest.mark.unit
class TestForkInitializerDoesNoNetworkIo:
    def test_a_stalled_hub_call_cannot_stall_the_fork_initializer(self, monkeypatch):
        """The incident's actual shape: not an error, a *duration*.

        ``login()`` swallowed failures already — its ``except Exception`` was never the
        problem. What killed the pool was the call taking longer than the fork budget
        while succeeding-or-failing eventually. So the discriminating test has to stall
        the Hub rather than break it.

        ⚠️ Patch ``hf_api.whoami`` — the module-level **bound alias** — not
        ``HfApi.whoami``: ``_login`` does ``from .hf_api import whoami`` at call time and
        binds the alias, so patching the class method intercepts nothing. An earlier draft
        of this test did exactly that and passed against the unfixed code.
        """
        hf_api = pytest.importorskip("huggingface_hub.hf_api")
        stall_seconds = PROC_ALIVE_TIMEOUT + 2.0
        monkeypatch.setattr(hf_api, "whoami", lambda *a, **k: time.sleep(stall_seconds))

        started = time.monotonic()
        init_worker_process()
        elapsed = time.monotonic() - started

        assert elapsed < PROC_ALIVE_TIMEOUT / 10, (
            f"init_worker_process took {elapsed:.3f}s against a {stall_seconds:.1f}s Hub "
            f"stall; celery SIGKILLs a forked child that has not signalled UP within "
            f"worker_proc_alive_timeout, whose floor is {PROC_ALIVE_TIMEOUT}s"
        )

    def test_logs_the_fork_lifecycle_so_a_stuck_child_is_visible_in_the_logs(
        self, monkeypatch, caplog
    ):
        """Entry with no matching exit, repeating, names the stuck phase directly.

        Issue #631 had to be reconstructed after the fact from ``asynpool``'s SIGKILL
        lines alone, which say a child died but not what it was doing.
        """

        with caplog.at_level(logging.INFO, logger="app.core.celery_worker_lifecycle"):
            init_worker_process()

        messages = [record.getMessage() for record in caplog.records]
        assert any("fork init started" in m for m in messages), messages
        assert any("fork init finished" in m for m in messages), messages
        assert any("elapsed=" in m for m in messages), messages


@pytest.mark.unit
class TestForkKillBudget:
    def test_worker_proc_alive_timeout_is_raised_above_celerys_default(self):
        """Nothing overrode celery's 4.0s default, and that is the loop's amplifier.

        This is defence in depth, not the fix: it stops ordinary contention on a loaded
        host from starting the loop at all. It must stay FINITE — a genuinely dead fork
        still has to be reaped.
        """
        configured = celery_app.conf.worker_proc_alive_timeout

        assert configured > PROC_ALIVE_TIMEOUT
        assert configured < 300, "the budget must stay finite; a dead fork must still be reaped"

    def test_the_budget_is_operator_tunable(self, monkeypatch):
        from app.core.env import env_float

        monkeypatch.setenv("CELERY_PROC_ALIVE_TIMEOUT", "12.5")
        assert env_float("CELERY_PROC_ALIVE_TIMEOUT", 30.0) == 12.5

    def test_a_garbage_budget_falls_back_instead_of_crashing_the_worker(self, monkeypatch):
        from app.core.env import env_float

        monkeypatch.setenv("CELERY_PROC_ALIVE_TIMEOUT", "not-a-number")
        assert env_float("CELERY_PROC_ALIVE_TIMEOUT", 30.0) == 30.0


class TestForkedChildLeavesParentConnectionsAlone:
    """A prefork child must drop the inherited pool WITHOUT closing the parent's sockets.

    The worker's MainProcess uses the engine before it forks (``verify_database_role`` on
    ``worker_init``), so every child inherits a pool holding a live connection whose socket
    it shares with the parent. SQLAlchemy's documented recipe ("Using Connection Pools with
    Multiprocessing or os.fork()") is ``engine.dispose(close=False)`` in the child: a plain
    ``dispose()`` CLOSES those connections, and closing a psycopg2 connection sends the
    server a Terminate message over the shared socket, which ends the parent's session.
    Every respawn (``--max-tasks-per-child``) then kills the parent's connection again.
    """

    def test_parent_connection_survives_a_child_running_the_fork_initializer(self, monkeypatch):
        import os

        from sqlalchemy import create_engine
        from sqlalchemy import text
        from sqlalchemy.pool import QueuePool

        from app.db import base as db_base

        # pre_ping off so a dead connection surfaces as an error instead of being replaced.
        parent_engine = create_engine(
            db_base.engine.url,
            poolclass=QueuePool,
            pool_size=1,
            max_overflow=0,
            pool_pre_ping=False,
        )
        pool = parent_engine.pool
        assert isinstance(pool, QueuePool)
        try:
            with parent_engine.connect() as conn:
                backend_pid = conn.execute(text("SELECT pg_backend_pid()")).scalar()
            assert pool.checkedin() == 1, "the parent must hold a pooled connection"

            monkeypatch.setattr(db_base, "engine", parent_engine)

            child = os.fork()
            if child == 0:  # runs in the forked child
                code = 0
                try:
                    init_worker_process()
                    # The child must not keep the parent's connection for its own use.
                    child_pool = db_base.engine.pool
                    if not isinstance(child_pool, QueuePool) or child_pool.checkedin() != 0:
                        code = 2
                except BaseException:
                    code = 1
                os._exit(code)
            _, status = os.waitpid(child, 0)
            exit_code = os.waitstatus_to_exitcode(status)
            assert exit_code != 2, "the child kept the inherited connection in its pool"
            assert exit_code == 0, "the fork initializer failed"

            with parent_engine.connect() as conn:
                still = conn.execute(text("SELECT pg_backend_pid()")).scalar()
            assert still == backend_pid, "the parent was handed a different connection"
        finally:
            parent_engine.dispose()
