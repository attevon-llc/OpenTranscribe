"""``tests/fixtures/query_budget.count_at_two_sizes`` and the logical count, with no database.

An in-memory SQLite engine only drives SQLAlchemy's ``before_execute`` and
``before_cursor_execute`` events; the counting is engine-agnostic. The Postgres-backed
self-test of ``count_statements`` is ``test_query_budget_helper.py``.
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.exc import StatementError

from tests.fixtures.query_budget import StatementBudgetError
from tests.fixtures.query_budget import count_at_two_sizes
from tests.fixtures.query_budget import count_statements

pytestmark = pytest.mark.unit


@pytest.fixture
def conn():
    engine = create_engine("sqlite://")
    with engine.connect() as connection:
        connection.execute(text("CREATE TABLE qb_row (id INTEGER PRIMARY KEY, n INTEGER)"))
        yield connection
    engine.dispose()


def _rows(conn, size: int) -> None:
    conn.execute(text("DELETE FROM qb_row"))
    conn.execute(text("INSERT INTO qb_row (n) VALUES (:n)"), [{"n": i} for i in range(size)])


def _held(conn, size: int) -> None:
    held = conn.execute(text("SELECT count(*) FROM qb_row")).scalar_one()
    assert held == size, f"control: {held} rows held, {size} asked"


def _two_sizes(conn, call, **kw):
    kw.setdefault("budget", 10)
    kw.setdefault("control", lambda size: _held(conn, size))
    return count_at_two_sizes(call, conn, include_app_engine=False, **kw)


def test_a_statement_per_row_is_refused(conn):
    def per_row(size: int) -> None:
        _rows(conn, size)
        for i in range(size):
            conn.execute(text("SELECT n FROM qb_row WHERE n = :i"), {"i": i})

    with pytest.raises(StatementBudgetError, match="grow with rows: 4 logical / 4 cursor at 2"):
        _two_sizes(conn, per_row)


def test_a_driver_statement_per_row_is_refused_on_the_cursor_count(conn):
    def per_row(size: int) -> None:
        _rows(conn, size)
        for i in range(size):
            conn.exec_driver_sql("SELECT n FROM qb_row WHERE n = ?", (i,))

    with pytest.raises(StatementBudgetError, match="2 logical / 4 cursor at 2, 2 / 14 at 12"):
        _two_sizes(conn, per_row)


def test_a_difference_in_the_logical_count_alone_is_refused(conn):
    """A statement that fails to compile fires ``before_execute`` but reaches no cursor."""

    def per_row(size: int) -> None:
        _rows(conn, size)
        for _ in range(size):
            with pytest.raises(StatementError):
                conn.execute(text("SELECT n FROM qb_row WHERE n = :missing"))

    with pytest.raises(StatementBudgetError, match="4 logical / 2 cursor at 2, 14 / 2 at 12"):
        _two_sizes(conn, per_row)


def test_a_read_by_set_passes_and_returns_the_large_runs_log(conn):
    def by_set(size: int) -> None:
        _rows(conn, size)
        conn.execute(text("SELECT n FROM qb_row WHERE n < :k"), {"k": size})

    log = _two_sizes(conn, by_set, budget=3)

    assert (log.logical, log.count) == (3, 3)
    assert log.matching("WHERE n <")


def test_going_over_the_budget_is_refused_even_at_equal_counts(conn):
    def three(size: int) -> None:
        _rows(conn, size)
        conn.execute(text("SELECT 1"))

    with pytest.raises(StatementBudgetError, match="3 logical / 3 cursor statements, budget 2"):
        _two_sizes(conn, three, budget=2)


def test_the_control_runs_after_each_size_outside_the_count(conn):
    seen: list[int] = []

    def control(size: int) -> None:
        for _ in range(size):
            conn.execute(text("SELECT 1"))
        _held(conn, size)
        seen.append(size)

    log = _two_sizes(conn, lambda size: _rows(conn, size), control=control, small=3, large=7)

    assert seen == [3, 7]
    assert log.count == 2


def test_a_failing_control_fails_the_check(conn):
    with pytest.raises(AssertionError, match="control: 1 rows held, 2 asked"):
        _two_sizes(conn, lambda size: _rows(conn, 1))


def test_sizes_must_stay_below_the_insertmanyvalues_page_size(conn):
    page = conn.dialect.insertmanyvalues_page_size
    with pytest.raises(ValueError, match=f"< {page}"):
        _two_sizes(conn, lambda size: None, large=page)
    with pytest.raises(ValueError):
        _two_sizes(conn, lambda size: None, small=5, large=5)


def test_an_engine_and_its_connection_count_once_and_savepoints_not_at_all(conn):
    with count_statements(conn, conn.engine, conn, include_app_engine=False) as log:
        with conn.begin_nested():
            conn.execute(text("SELECT 1 AS qb_once"))

    assert log.statements == ["SELECT 1 AS qb_once"]
    assert log.logical == 1
