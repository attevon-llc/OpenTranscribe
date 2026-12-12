"""The advisory lock that isolates schema DDL from the other xdist workers.

Lives in its own module so ``conftest.py`` and the handful of tests that open their own
DB connection share **one** definition of the key. A second literal copy of the key would
silently stop protecting anything the moment either copy changed.

Background: ``ALTER TABLE`` / ``DROP TABLE`` take Postgres's ``ACCESS EXCLUSIVE`` lock, and
for a foreign key that extends to the *referenced* table. Under ``-n auto`` nearly every
other worker is writing ``user`` rows, so unisolated DDL deadlocks against unrelated tests
(issue #389). Ordinary tests hold this lock SHARED for their transaction; a DDL test holds
it EXCLUSIVE, which drains every other worker — so it is expensive and belongs only on
tests that really execute DDL (issue #431).
"""

from __future__ import annotations

import re
import threading
import weakref
from typing import TYPE_CHECKING

from sqlalchemy import create_engine
from sqlalchemy import event
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

#: Postgres advisory-lock namespace reserved for test-suite DDL isolation (issue #389).
#: Uses the 2-key ``(classid, objid)`` form, which is a separate namespace from single-key
#: ``pg_advisory_lock(N)`` calls — ``app/db/migrations.py``'s startup guard uses ``42``.
DDL_ISOLATION_LOCK_KEY = (990389, 1)

#: How long to wait for the lock before failing. Raw DBAPI connections (and a transaction that
#: began while this process held the lock and outlives that hold) still bypass it, so a genuine
#: cross-connection cycle remains possible. Without a timeout it presents as a suite that
#: never finishes.
#:
#: Sized against the *drain*, not the DDL. An EXCLUSIVE acquisition waits for every in-flight
#: SHARED holder to finish, and each ordinary test holds the shared lock for its whole
#: lifetime — so the wait is bounded by the slowest test running concurrently, not by the DDL
#: statement. Measured: 10 s failed 7 of the 14 ``ddl_exclusive`` tests with
#: ``LockNotAvailable`` on a suite whose p99 test is ~20 s and whose slowest setup was 20.9 s.
#: 120 s clears that with headroom while staying well inside the 300 s pytest timeout, so a
#: real deadlock still surfaces as a clear Postgres error rather than a hung run.
DDL_LOCK_TIMEOUT = "120s"


def acquire_ddl_lock_exclusive(connection: Connection) -> None:
    """Take the DDL isolation lock EXCLUSIVE on a SQLAlchemy connection.

    Blocks until every in-flight ordinary test finishes, and blocks new ones from starting,
    until this transaction ends. ``pg_advisory_xact_lock`` releases on commit *or* rollback,
    so a failing test cannot wedge the suite.
    """
    # A test hold taken earlier in this test (a fixture touched the database first) is this
    # process's own SHARED lock: EXCLUSIVE would wait on it until lock_timeout.
    release_test_hold()
    _begin_and_hold(connection, _EXCLUSIVE)
    connection.execute(text(f"SET LOCAL lock_timeout = '{DDL_LOCK_TIMEOUT}'"))
    connection.execute(
        text("SELECT pg_advisory_xact_lock(:k1, :k2)"),
        {"k1": DDL_ISOLATION_LOCK_KEY[0], "k2": DDL_ISOLATION_LOCK_KEY[1]},
    )
    serialize_auth_config_writes(connection)


def acquire_ddl_lock_shared(connection: Connection) -> None:
    """Take the DDL isolation lock SHARED — what every ordinary DB test does.

    Also arms ``serialize_auth_config_writes``: this is the one call every DB-backed test
    makes on its connection before anything else, so it is the place that covers them all.
    """
    _begin_and_hold(connection, _SHARED)
    serialize_auth_config_writes(connection)
    connection.execute(
        text("SELECT pg_advisory_xact_lock_shared(:k1, :k2)"),
        {"k1": DDL_ISOLATION_LOCK_KEY[0], "k2": DDL_ISOLATION_LOCK_KEY[1]},
    )


def acquire_ddl_lock_exclusive_raw(cursor) -> None:  # psycopg2 cursor
    """Same lock, for a test holding a raw DBAPI cursor instead of a SQLAlchemy connection.

    ``tests/unit/test_uuid7_migration_guard.py`` needs this: it exercises the v368 migration
    guard's raw ``DO $$`` block, which scans ``information_schema`` for ``public`` tables with
    a non-native ``uuid`` column and runs ``ALTER TABLE`` on each match. That loop is empty on
    a correctly migrated database, but "empty in practice" is a runtime accident, not
    isolation — a match would ALTER a real table with no coordination at all.
    """
    release_test_hold()
    cursor.execute(f"SET LOCAL lock_timeout = '{DDL_LOCK_TIMEOUT}'")
    cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", DDL_ISOLATION_LOCK_KEY)


#: Advisory-lock key serialising **writers of the ``auth_config`` table** across xdist workers.
#: Separate from ``DDL_ISOLATION_LOCK_KEY`` (that one is shared by every test; this one is
#: exclusive between the few that write ``auth_config``).
AUTH_CONFIG_WRITE_LOCK_KEY = (990389, 2)

_AUTH_CONFIG_WRITE = re.compile(
    r"^\s*(INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+\"?auth_config\"?(?![\w])", re.I
)


def serialize_auth_config_writes(connection: Connection) -> None:
    """Make this test's first ``auth_config`` write take a cross-worker advisory lock.

    ``db_session`` isolates a test by never committing its outer transaction, so the unique
    index entries it inserts into ``auth_config`` stay as uncommitted row locks until the test
    ends. ``POST /migrate`` inserts every missing key in one request; another worker's test
    inserting an overlapping set in a different order waits on the first, which waits on it
    back — ``DeadlockDetected`` on ``auth_config_config_key_key``, surfacing as a 500 from the
    handler's broad ``except``. Order-dependent and rare, which is why it passed alone.

    Taking one transaction-scoped advisory lock *before* the first write (and holding it to
    rollback, exactly as long as the row locks) removes the cycle: a second writer waits at
    the lock holding no ``auth_config`` row lock. It hooks the SQL rather than a module list,
    so a new test that writes the table is covered without anyone remembering a marker.
    """
    held = False

    @event.listens_for(connection, "before_cursor_execute")
    def _lock_before_first_write(conn, cursor, statement, parameters, context, executemany):
        nonlocal held
        if held or not _AUTH_CONFIG_WRITE.match(statement):
            return
        held = True
        conn.exec_driver_sql("SELECT pg_advisory_xact_lock(%s, %s)", AUTH_CONFIG_WRITE_LOCK_KEY)


# --- every other connection the test process opens --------------------------------------------
#
# ``db_session`` and the helpers above lock only the connection they are handed. App code opens
# its own: ``SessionLocal()`` (``app/db/session_utils.py``, ``app/utils/prompt_manager.py``, ...),
# Core connections (``app/auth/direct_auth.py``), the audit spool's and the readiness probe's
# engines, Celery tasks run eagerly. Before this hook those held no lock, so an EXCLUSIVE drain did
# not wait for them and ``DROP TABLE tag_share`` deadlocked against another worker's app session
# writing a referenced ``user``/``tag`` row.
#
# Class-level ``ConnectionEvents`` on ``Engine`` reach every engine in the process, including ones
# created later (SQLAlchemy 2.0, "Core Events" > ``ConnectionEvents``: listeners "can be associated
# with any Connection or Engine class or instance"; ``begin``/``commit``/``rollback`` bracket a
# transaction, ``before_cursor_execute`` precedes each statement). The lock is taken at the first
# statement, not at ``begin``, so a connection that is about to call ``acquire_ddl_lock_exclusive``
# itself is registered first and never takes SHARED ahead of EXCLUSIVE (two such workers would
# each hold SHARED and wait for the other).

_SHARED = "shared"
_EXCLUSIVE = "exclusive"

_SHARED_SQL = "SELECT pg_advisory_xact_lock_shared(%s, %s)"

_guard = threading.Lock()
#: Engines on a database private to this process (a per-module clone, ``fixtures/db_template.py``).
#: The hook leaves their connections alone: an advisory lock is local to its database (PostgreSQL
#: 17, ``pg_locks``: "Advisory locks are local to each database"), so a hold taken there protects
#: nothing in the shared database, and as this process's hold it would stop the shared database's
#: connections from taking the one that does.
_private_engines: weakref.WeakSet[Engine] = weakref.WeakSet()
#: Connections of this process whose open transaction holds the lock, and in which mode.
_holders: weakref.WeakKeyDictionary[Connection, str] = weakref.WeakKeyDictionary()
#: Connections whose current transaction has already been dealt with; reset at ``begin``.
_decided: weakref.WeakSet[Connection] = weakref.WeakSet()
_installed = False


def _hold(connection: Connection, mode: str) -> None:
    with _guard:
        _holders[connection] = mode
        _decided.add(connection)


def _begin_and_hold(connection: Connection, mode: str) -> None:
    # Begin first: an autobegin triggered by the lock statement itself would fire ``begin``
    # and forget the registration, and the hook would then take SHARED ahead of this mode.
    if not connection.in_transaction():
        connection.begin()
    _hold(connection, mode)


def held_mode() -> str | None:
    """The strongest mode in which this process currently holds the lock, or ``None``."""
    with _guard:
        modes = set(_holders.values())
    if _EXCLUSIVE in modes:
        return _EXCLUSIVE
    return _SHARED if modes else None


def _forget(conn: Connection) -> None:
    with _guard:
        _holders.pop(conn, None)
        _decided.discard(conn)


def _take_shared_before_first_statement(
    conn, cursor, statement, parameters, context, executemany
) -> None:
    with _guard:
        if conn in _decided:
            return
        _decided.add(conn)
    if conn.engine in _private_engines:
        return
    if conn.dialect.name != "postgresql":
        return
    dbapi_connection = conn.connection.dbapi_connection
    if dbapi_connection is None or getattr(dbapi_connection, "autocommit", False):
        return  # no transaction to hold an xact lock for
    if held_mode() is not None:
        # EXCLUSIVE: this process is the DDL test; the drain already happened, and a SHARED
        # request would wait on our own lock, a cycle Postgres cannot see.
        # SHARED: this process's own holder already keeps any EXCLUSIVE from being granted for
        # as long as the test runs. Asking again would at best duplicate that hold, and a
        # blocking request would queue behind a waiting EXCLUSIVE that waits on our holder.
        return
    if _in_test:
        _take_test_hold(conn.engine)
        return
    # Outside a test (session fixtures, collection): this connection's own transaction holds it.
    # A separate cursor: ``cursor`` may be a named (server-side) cursor, which runs one query.
    # No timeout of its own: any wait here is behind an EXCLUSIVE holder or waiter, and that
    # transaction carries DDL_LOCK_TIMEOUT, which bounds every cycle through it.
    with dbapi_connection.cursor() as own:
        own.execute(_SHARED_SQL, DDL_ISOLATION_LOCK_KEY)
    _hold(conn, _SHARED)


# --- one hold per test ---------------------------------------------------------------------------
#
# Locking per connection made every new connection's first statement a point where it could wait
# out another worker's DDL drain, mid-test. Race tests that pin an interleaving against a clock
# (``test_trash_restore_purge_race``: a restore must run before ``purge_after`` passes) then saw
# that wait as the race going the other way. ``db_session`` already holds the lock for its test's
# whole life; a test without it now gets the same: the first connection to touch the database
# opens one holder transaction that lives until teardown, so any wait happens once, at the first
# database touch, and never between the steps a test is timing.

_in_test = False
_test_hold: Connection | None = None
_test_hold_lock = threading.Lock()
#: One NullPool engine per database URL for the holders. Never the app's own pool: tests count
#: its checked-out connections (``test_auth_releases_connection``), and a size-1 pool would
#: have no connection left for the code under test.
_hold_engines: dict[str, Engine] = {}


def _hold_engine(engine: Engine) -> Engine:
    key = engine.url.render_as_string(hide_password=False)
    hold_engine = _hold_engines.get(key)
    if hold_engine is None:
        hold_engine = create_engine(engine.url, poolclass=NullPool)
        _hold_engines[key] = hold_engine
    return hold_engine


def _take_test_hold(engine: Engine) -> None:
    global _test_hold
    with _test_hold_lock:
        if held_mode() is not None:
            return  # another thread of this test took it first
        holder = _hold_engine(engine).connect()
        _begin_and_hold(holder, _SHARED)  # registered first, so the hook skips its statement
        holder.exec_driver_sql(_SHARED_SQL, DDL_ISOLATION_LOCK_KEY)
        _test_hold = holder


def release_test_hold() -> None:
    """End this test's hold, if one was taken. Safe to call when there is none."""
    global _test_hold
    with _test_hold_lock:
        holder, _test_hold = _test_hold, None
    if holder is None:
        return
    try:
        holder.rollback()
    except DBAPIError as exc:
        # A test that terminates backends (pg_terminate_backend) can take the holder with it;
        # its lock went with the session. Anything else is a real error.
        if not exc.connection_invalidated:
            raise
    finally:
        _forget(holder)
        holder.close()


def begin_test() -> None:
    """Mark the start of a test: connections opened from here share one hold."""
    global _in_test
    _in_test = True


def end_test() -> None:
    """Mark the end of a test and release its hold."""
    global _in_test
    _in_test = False
    release_test_hold()


def register_private_engine(engine: Engine) -> None:
    """Exempt ``engine`` from the hook: its database is private to this process (see above)."""
    with _guard:
        _private_engines.add(engine)


def install_connection_lock_hook() -> None:
    """Make every connection in this process take the lock SHARED for its transaction.

    Idempotent. Inert until a statement reaches Postgres, so a run with no database pays nothing.
    """
    global _installed
    if _installed:
        return
    event.listen(Engine, "begin", _forget)
    event.listen(Engine, "commit", _forget)
    event.listen(Engine, "rollback", _forget)
    event.listen(Engine, "before_cursor_execute", _take_shared_before_first_statement)
    _installed = True
