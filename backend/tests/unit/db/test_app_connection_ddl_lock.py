"""App-opened database sessions take part in the DDL isolation lock.

``db_session`` takes ``tests/fixtures/db_locks.py``'s advisory lock on ITS connection, but app code
opens its own ``SessionLocal()`` sessions (``app/db/session_utils.py``,
``app/services/summaries/prompt_manager.py``, the Core logins in ``app/auth/direct_auth.py``, ...). Before
these tests those sessions held no lock at all, so a ``ddl_exclusive`` test's drain did not
wait for them: ``DROP TABLE tag_share`` deadlocked against another worker's app session
writing a referenced row (``test_detection_stamps_lower_without_the_table``).

The guard has to cover both sides: an app session must hold the SHARED lock, and an app
session opened while this same process holds the lock EXCLUSIVE must not wait on it (a wait
that Postgres cannot see as a deadlock, because the holder is idle in this process).
"""

from __future__ import annotations

import threading
import uuid

import pytest
from sqlalchemy import text

from tests.conftest import engine
from tests.fixtures import db_locks
from tests.fixtures.db_locks import DDL_ISOLATION_LOCK_KEY

_ADVISORY_MODES = text(
    "SELECT mode FROM pg_locks WHERE locktype = 'advisory' AND classid = :k1 AND objid = :k2 "
    "AND objsubid = 2 AND granted AND pid = :pid ORDER BY mode"
)


def _modes_held_by(pid: int) -> list[str]:
    with engine.connect() as observer:
        rows = observer.execute(
            _ADVISORY_MODES,
            {"k1": DDL_ISOLATION_LOCK_KEY[0], "k2": DDL_ISOLATION_LOCK_KEY[1], "pid": pid},
        )
        return [row[0] for row in rows]


def _holder_pid() -> int:
    holder = db_locks._test_hold
    assert holder is not None, "the first database touch of this test took no hold"
    return int(holder.exec_driver_sql("SELECT pg_backend_pid()").scalar_one())


def test_an_app_session_is_covered_by_one_hold_that_outlives_its_commit():
    """Without ``db_session``, the first connection opens the test's hold; it lasts the test."""
    from app.db.base import SessionLocal

    with SessionLocal() as app_session:
        pid = app_session.execute(text("SELECT pg_backend_pid()")).scalar_one()
        holder = _holder_pid()
        assert holder != pid
        assert _modes_held_by(holder) == ["ShareLock"]
        app_session.commit()
    assert _modes_held_by(holder) == ["ShareLock"], "the hold ended with the app session"


def test_later_connections_in_the_same_test_never_wait_again():
    """The race-test shape: two threads, each with its own session, after the hold exists.

    ``test_trash_restore_purge_race`` failed when a new connection's first statement waited out
    another worker's DDL drain between two steps it was timing. Later connections now take no
    lock of their own, so nothing between the steps can wait on the drain.
    """
    from app.db.base import SessionLocal

    with SessionLocal() as first:
        first.execute(text("SELECT 1"))
    holder = _holder_pid()
    seen: list[tuple[int, list[str]]] = []

    def _open() -> None:
        with SessionLocal() as later:
            pid = int(later.execute(text("SELECT pg_backend_pid()")).scalar_one())
            seen.append((pid, _modes_held_by(pid)))

    threads = [threading.Thread(target=_open) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(15)
    assert len(seen) == 2, seen
    assert all(modes == [] for _pid, modes in seen), f"a later connection took a lock: {seen}"
    assert db_locks._test_hold is not None
    assert _holder_pid() == holder, "a second hold was opened"


def test_an_app_session_inside_a_db_session_test_is_covered_by_the_tests_own_hold(db_session):
    """The test's SHARED hold covers its app sessions; asking again could queue behind a waiter.

    Deterministic on purpose: an earlier version had the app session try for its own SHARED
    lock, and asserted it got one. That fails whenever another worker's ``ddl_exclusive`` test
    is already queued, which is the very case the hold exists for.
    """
    from app.db.base import SessionLocal

    test_pid = db_session.execute(text("SELECT pg_backend_pid()")).scalar_one()
    with SessionLocal() as app_session:
        pid = app_session.execute(text("SELECT pg_backend_pid()")).scalar_one()
        assert pid != test_pid
        assert _modes_held_by(test_pid) == ["ShareLock"]
        assert _modes_held_by(pid) == []


@pytest.mark.ddl_exclusive
def test_app_code_in_a_ddl_exclusive_test_does_not_wait_on_its_own_lock(db_session):
    from app.db.base import SessionLocal

    table = f"ddl_lock_probe_{uuid.uuid4().hex[:8]}"
    db_session.execute(text(f"CREATE TABLE {table} (id integer)"))
    seen: dict[str, int] = {}

    def _app_request() -> None:
        with SessionLocal() as app_session:
            seen["pid"] = app_session.execute(text("SELECT pg_backend_pid()")).scalar_one()
            seen["users"] = app_session.execute(text('SELECT count(*) FROM "user"')).scalar_one()

    # A thread, so a wait fails this test instead of hanging the worker: the rollback at
    # teardown releases the EXCLUSIVE lock and lets a blocked thread finish on its own.
    worker = threading.Thread(target=_app_request, daemon=True)
    worker.start()
    worker.join(timeout=15)
    assert not worker.is_alive(), "an app session blocked on this test's own EXCLUSIVE lock"
    assert "users" in seen
