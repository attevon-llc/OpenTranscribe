"""Statement counting for N+1 regression checks (issue #1337).

A thin shared wrapper over SQLAlchemy's documented ``before_execute`` (one per
``Connection.execute``) and ``before_cursor_execute`` (one per DBAPI call) events
(https://docs.sqlalchemy.org/en/20/core/events.html#sqlalchemy.events.ConnectionEvents.before_cursor_execute),
the mechanism ``test_privacy_purge_opensearch_scope.py`` already uses ad hoc. Not reusable from
``app.core.db_metrics``: that counter is registered on the app engine and keyed per request,
while tests run on their own engine and connection (``tests/conftest.py``).

Assert that the count is EQUAL across two sizes of the driving entity, not that it is below a
magic number: equality survives a legitimate new query, a ceiling does not. Always add a control
assertion that the response really held both sizes' rows, so an empty result cannot pass.
``count_at_two_sizes`` runs both sizes and checks both counts, the budget and the control.
Adapted from OpenProcessor ``tests/fixtures/statement_budget.py`` (synchronous here).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from dataclasses import field

from sqlalchemy import event
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine
from sqlalchemy.sql.expression import ReleaseSavepointClause
from sqlalchemy.sql.expression import RollbackToSavepointClause
from sqlalchemy.sql.expression import SavepointClause

# The savepoint dance of the db_session fixture and its advisory-lock calls are harness noise.
HARNESS = re.compile(
    r"^\s*(SAVEPOINT|RELEASE SAVEPOINT|ROLLBACK TO SAVEPOINT)\b|pg_advisory", re.IGNORECASE
)

_SAVEPOINTS = (SavepointClause, ReleaseSavepointClause, RollbackToSavepointClause)


def _logical_harness(clauseelement: object) -> bool:
    """A savepoint construct, or a ``text()`` the harness pattern names. Never ``str()`` an
    arbitrary clause here: compiling it without its dialect can fail."""
    if isinstance(clauseelement, _SAVEPOINTS):
        return True
    sql = getattr(clauseelement, "text", None)
    return isinstance(sql, str) and bool(HARNESS.search(sql))


class StatementBudgetError(AssertionError):
    """A call made more statements than its budget, or a different number at two sizes."""


@dataclass
class StatementLog:
    """Statements executed while a ``count_statements`` block was open.

    ``statements`` are the DBAPI cursor executions (``before_cursor_execute``); ``logical``
    counts ``Connection.execute`` calls (``before_execute``), which ``insertmanyvalues`` may
    split into several cursor executions and which ``exec_driver_sql`` does not fire.
    """

    statements: list[str] = field(default_factory=list)
    logical: int = 0

    @property
    def count(self) -> int:
        return len(self.statements)

    def matching(self, pattern: str) -> list[str]:
        regex = re.compile(pattern, re.IGNORECASE | re.DOTALL)
        return [s for s in self.statements if regex.search(s)]

    def describe(self) -> str:
        """Numbered statements, for an assertion message."""
        return "\n".join(f"{i:3d}. {s[:200]!r}" for i, s in enumerate(self.statements, 1))


@contextmanager
def count_statements(
    *targets: Engine | Connection,
    include_app_engine: bool = True,
    cold_auth_cache: bool = True,
) -> Iterator[StatementLog]:
    """Record every statement executed on ``targets`` (plus the app engine) inside the block.

    ``targets`` is normally ``db_session.connection()``. About 20 app paths open their own
    ``SessionLocal()`` during a request, so the app engine is listened to as well; a statement
    seen by both an engine and one of its connections is counted once.

    ``cold_auth_cache=False`` keeps the process auth/banner cache as the previous block left it,
    for a test whose subject is the warm-cache path itself.
    """
    # The login-banner gate answers from a process-level cache after its first read, so the
    # first block would count one more statement than a later one. Start every block cold.
    from app.core.process_auth_settings import clear_process_auth_settings_cache

    if cold_auth_cache:
        clear_process_auth_settings_cache()
    listen_on: list[Engine | Connection] = list(targets)
    if include_app_engine:
        from app.db.base import engine as app_engine

        listen_on.append(app_engine)

    # A listener on an engine also fires for its connections, so a connection whose engine is
    # listened to already would count every statement twice.
    # The same target named twice is listened to once.
    engines = [t for t in listen_on if isinstance(t, Engine)]
    unique = {id(t): t for t in listen_on}.values()
    listen_on = [
        t for t in unique if not (isinstance(t, Connection) and any(t.engine is e for e in engines))
    ]

    log = StatementLog()

    def record_logical(conn, clauseelement, multiparams, params, execution_options):
        if not _logical_harness(clauseelement):
            log.logical += 1

    def record(conn, cursor, statement, parameters, context, executemany):
        if not HARNESS.search(statement):
            log.statements.append(statement)

    for target in listen_on:
        event.listen(target, "before_execute", record_logical)
        event.listen(target, "before_cursor_execute", record)
    try:
        yield log
    finally:
        for target in listen_on:
            event.remove(target, "before_execute", record_logical)
            event.remove(target, "before_cursor_execute", record)


def count_at_two_sizes(
    call: Callable[[int], object],
    *targets: Engine | Connection,
    small: int = 2,
    large: int = 12,
    budget: int,
    control: Callable[[int], None],
    include_app_engine: bool = True,
) -> StatementLog:
    """Run ``call(small)`` and ``call(large)`` and return the large run's log.

    Raises ``StatementBudgetError`` when the logical or the cursor count differs between the
    two sizes (a statement per row), or when either exceeds ``budget``. ``control(size)`` runs
    after each call, outside the count, and must assert the response held ``size`` rows, so an
    empty result cannot pass. Both sizes stay below every target's
    ``insertmanyvalues_page_size``: past it one logical insert becomes several cursor
    executions (https://docs.sqlalchemy.org/en/20/core/connections.html#insert-many-values-behavior-for-insert-statements).
    """
    page = min((t.dialect.insertmanyvalues_page_size for t in targets), default=1000)
    if not 0 < small < large < page:
        raise ValueError(f"need 0 < small < large < {page}, got {small} and {large}")
    runs: list[StatementLog] = []
    for size in (small, large):
        with count_statements(*targets, include_app_engine=include_app_engine) as log:
            call(size)
        control(size)
        runs.append(log)
    a, b = runs
    if (a.logical, a.count) != (b.logical, b.count):
        raise StatementBudgetError(
            f"statements grow with rows: {a.logical} logical / {a.count} cursor at {small}, "
            f"{b.logical} / {b.count} at {large}\n{b.describe()}"
        )
    if max(b.logical, b.count) > budget:
        raise StatementBudgetError(
            f"{b.logical} logical / {b.count} cursor statements, budget {budget}\n{b.describe()}"
        )
    return b
