"""The statements a call really issued, and their plans read the way a request runs them.

**Capture.** :func:`capture` listens to SQLAlchemy's ``before_cursor_execute`` on the session's
connection, so it sees every statement the driver ran -- ``Session.execute``, ``scalar(s)``,
ORM loads and flushes, Core and ``text()`` alike -- with the driver's own SQL and parameters
(https://docs.sqlalchemy.org/en/20/core/events.html#sqlalchemy.events.ConnectionEvents.before_cursor_execute).
A spy on ``Session.execute`` misses ``Session.scalar``/``scalars``, which call the session
internals directly.

**Explain.** :func:`app_explain` re-runs one captured statement as
``EXPLAIN (FORMAT JSON[, ANALYZE][, BUFFERS])`` with the captured parameters
(``Connection.exec_driver_sql``), so arrays, UUIDs and JSON need no ``literal_binds`` rendering
(https://www.postgresql.org/docs/17/sql-explain.html). It runs inside a savepoint that is always
rolled back -- an ``ANALYZE`` of a write leaves nothing, and every ``SET LOCAL`` is undone ("The
effects of SET or SET LOCAL are also canceled by rolling back to a savepoint that is earlier
than the command", https://www.postgresql.org/docs/17/sql-set.html) -- after taking the request
role: ``SET LOCAL ROLE`` to ``POSTGRES_APP_USER`` when one is configured, then that role's
intended settings (``app.db.roles.APP_ROLE_SETTINGS``) through ``set_config(..., true)``,
because ``ALTER ROLE ... SET`` applies at login, not on ``SET ROLE``
(https://www.postgresql.org/docs/17/sql-alterrole.html).

Two modes. ``forced=True`` adds ``SET LOCAL enable_seqscan = off``
(https://www.postgresql.org/docs/17/runtime-config-query.html#RUNTIME-CONFIG-QUERY-ENABLE): a plan
that still scans a table sequentially has no usable index -- proof that an index *can* serve the
query, not that the planner *chooses* it. The default (natural) asserts the planner's own choice
over a seeded, ``ANALYZE``d world.

A plan with a ``JIT`` section is refused (a request-path statement is short; JIT only pays off
for long queries, https://www.postgresql.org/docs/17/jit-decision.html), as is a plan that sorted
or hashed on disk. Node fields are those of https://www.postgresql.org/docs/17/using-explain.html.

**Import it as** ``import app_plan`` / ``from app_plan import ...`` (``tests/`` is on
``sys.path``), never ``tests.app_plan``: that would be a second module object whose
``COVERAGE_SINK`` the ``--plan-coverage-out`` option never fills. The plan-coverage guard also
counts only files that import it that way.

Adapted from OpenProcessor ``tests/db/_app_plan.py`` (``scanned``, ``rows_read``,
``buffers_touched``, ``refuses_spill``, ``check_no_jit``, ``COVERAGE_SINK``) without its
row-level-security and psycopg-specific binding: OpenTranscribe has no RLS.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import event
from sqlalchemy import text

from app.core.config import settings
from app.db.roles import APP_ROLE_SETTINGS
from tests.fixtures.query_budget import HARNESS

if __name__ == "tests.app_plan":
    raise ImportError("import this module as `app_plan`, not `tests.app_plan` (see its docstring)")

#: The role a request runs as; ``None`` explains as the connecting role.
APP_ROLE: str | None = settings.POSTGRES_APP_USER or None

#: Set to a list by ``--plan-coverage-out`` (:func:`enable_coverage`): one
#: ``{"text": <statement>, "node": <pytest node id>}`` per explained statement.
COVERAGE_SINK: list[dict[str, str]] | None = None


@dataclass(frozen=True)
class Captured:
    """One statement as the driver received it."""

    statement: str
    parameters: Any
    executemany: bool = False


def capture(db: Any, call: Callable[[], object]) -> list[Captured]:
    """Run ``call`` and return every statement it issued on ``db``'s connection, harness noise
    (the fixture's savepoints, the DDL lock's advisory calls) left out."""
    conn = db.connection()
    seen: list[Captured] = []

    def record(_conn, _cursor, statement, parameters, _context, executemany):
        if not HARNESS.search(statement):
            seen.append(Captured(statement, parameters, executemany))

    event.listen(conn, "before_cursor_execute", record)
    try:
        call()
    finally:
        event.remove(conn, "before_cursor_execute", record)
    return seen


class JitInPlanError(AssertionError):
    """The plan carries a ``JIT`` section."""


class SpillInPlanError(AssertionError):
    """The plan sorted or hashed on disk."""


def _values(rows: Iterable[Any]) -> Iterator[Any]:
    """The first column of each EXPLAIN row, a JSON document parsed when it came back as text."""
    for row in rows:
        value = row[0] if row else None
        if isinstance(value, str) and value.lstrip().startswith("["):
            value = json.loads(value)
        yield value


def _json_nodes(rows: Iterable[Any]) -> Iterator[dict[str, Any]]:
    for value in _values(rows):
        if isinstance(value, list):
            for doc in value:
                if isinstance(doc, dict) and isinstance(doc.get("Plan"), dict):
                    yield from nodes(doc["Plan"])


def check_no_jit(rows: list[Any], statement: object = "") -> None:
    """Refuse a plan (the rows of an ``EXPLAIN``, text or JSON) that has a ``JIT`` section."""
    for value in _values(rows):
        text_jit = isinstance(value, str) and value.lstrip().startswith("JIT:")
        json_jit = isinstance(value, list) and any(
            isinstance(d, dict) and "JIT" in d for d in value
        )
        if text_jit or json_jit:
            raise JitInPlanError(f"the plan was JIT-compiled: {_head(statement)}")


_TEXT_SPILL = re.compile(
    r"external (merge|sort)|Disk: |Disk Usage: |\bBatches: (?!1\b)\d+|\btemp (read|written)="
)


def _node_spilled(node: dict[str, Any]) -> bool:
    return (
        node.get("Sort Space Type") == "Disk"
        or str(node.get("Sort Method", "")).startswith("external")
        or int(node.get("Disk Usage", 0)) > 0
        or int(node.get("Hash Batches", 1)) > 1
        or int(node.get("HashAgg Batches", 1)) > 1
        or int(node.get("Temp Written Blocks", 0)) > 0
    )


def refuses_spill(rows: list[Any], statement: object = "") -> None:
    """Refuse a plan (the rows of an ``EXPLAIN ANALYZE``, text or JSON) that spilled to disk: an
    external sort, a hash or hash aggregate in more than one batch, or temp blocks written."""
    lines = [v for v in _values(rows) if isinstance(v, str)]
    if any(_TEXT_SPILL.search(line) for line in lines) or any(
        map(_node_spilled, _json_nodes(rows))
    ):
        raise SpillInPlanError(f"the plan spilled to disk: {_head(statement)}")


def _head(statement: object) -> str:
    return " ".join(str(statement).split())[:200]


def _record_coverage(statement: str) -> None:
    if COVERAGE_SINK is not None:
        node = os.environ.get("PYTEST_CURRENT_TEST", "")
        COVERAGE_SINK.append({"text": statement, "node": node})


def app_explain(
    db: Any,
    captured: Captured,
    *,
    analyze: bool = False,
    buffers: bool = False,
    forced: bool = False,
) -> dict[str, Any]:
    """The root plan node of ``captured``, explained as the request role (module docstring)."""
    conn = db.connection()
    options = ["FORMAT JSON", *(["ANALYZE"] if analyze else []), *(["BUFFERS"] if buffers else [])]
    params = captured.parameters[0] if captured.executemany else captured.parameters
    savepoint = conn.begin_nested()
    try:
        if APP_ROLE:
            conn.exec_driver_sql(
                f"SET LOCAL ROLE {conn.dialect.identifier_preparer.quote(APP_ROLE)}"
            )
        for name, value in APP_ROLE_SETTINGS:
            conn.execute(text("SELECT set_config(:n, :v, true)"), {"n": name, "v": value})
        if forced:
            conn.exec_driver_sql("SET LOCAL enable_seqscan = off")
        explain = f"EXPLAIN ({', '.join(options)}) {captured.statement}"
        rows = conn.exec_driver_sql(explain, params).fetchall()
    finally:
        savepoint.rollback()
    check_no_jit(rows, captured.statement)
    refuses_spill(rows, captured.statement)
    _record_coverage(captured.statement)
    (document,) = next(_values(rows))
    root: dict[str, Any] = document["Plan"]
    return root


def explain_last(db: Any, call: Callable[[], object], **options: bool) -> dict[str, Any]:
    """:func:`app_explain` of the last statement ``call`` issued."""
    captured = capture(db, call)
    assert captured, "the call issued no statement"
    return app_explain(db, captured[-1], **options)


# --- reading a plan -------------------------------------------------------------------------


def nodes(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Every node of a plan, root first."""
    yield plan
    for child in plan.get("Plans", []):
        yield from nodes(child)


def index_scans(plan: dict[str, Any], _heap: str | None = None) -> list[tuple[str, str | None]]:
    """``(index, table)`` for every node that reads an index. A bitmap index scan names no table:
    it takes the table of the bitmap heap scan above it."""
    relation = plan.get("Relation Name") or (
        _heap if plan["Node Type"].startswith("Bitmap") else None
    )
    heap = relation if plan["Node Type"] == "Bitmap Heap Scan" else _heap
    own = [(plan["Index Name"], relation)] if "Index Name" in plan else []
    return own + [hit for child in plan.get("Plans", []) for hit in index_scans(child, heap)]


def render(plan: dict[str, Any], depth: int = 0) -> str:
    """A compact text tree of a plan, for assertion messages."""
    parts = [plan["Node Type"]]
    if "Index Name" in plan:
        parts.append(f"using {plan['Index Name']}")
    if "Relation Name" in plan:
        parts.append(f"on {plan['Relation Name']}")
    for key in ("Subplan Name", "Index Cond", "Recheck Cond", "Filter"):
        if key in plan:
            parts.append(f"[{key}: {plan[key]}]")
    lines = ["  " * depth + " ".join(parts)]
    lines += [render(child, depth + 1) for child in plan.get("Plans", [])]
    return "\n".join(lines)


def assert_index_used(plan: dict[str, Any], index_name: str | None = None) -> None:
    """The plan reads ``index_name`` (any index when ``None``)."""
    used = [name for name, _ in index_scans(plan)]
    assert used if index_name is None else index_name in used, render(plan)


def assert_no_seq_scan(plan: dict[str, Any], tables: str | Iterable[str] | None = None) -> None:
    """No sequential scan of ``tables`` (of any table when ``None``)."""
    names = {tables} if isinstance(tables, str) else None if tables is None else set(tables)
    offenders = [
        n.get("Relation Name")
        for n in nodes(plan)
        if n["Node Type"] == "Seq Scan" and (names is None or n.get("Relation Name") in names)
    ]
    assert not offenders, f"sequential scan of {offenders}\n{render(plan)}"


def assert_no_sort(plan: dict[str, Any]) -> None:
    """No ``Sort`` or ``Incremental Sort`` node: an index already yields the order."""
    sorts = [n["Node Type"] for n in nodes(plan) if n["Node Type"].endswith("Sort")]
    assert not sorts, f"{sorts}\n{render(plan)}"


def subplans(plan: dict[str, Any]) -> list[str]:
    """The names of the correlated subplans of a plan (not its init plans)."""
    return [n["Subplan Name"] for n in nodes(plan) if n.get("Parent Relationship") == "SubPlan"]


def assert_scope_in_index_cond(plan: dict[str, Any], table: str, column: str) -> None:
    """Every scan of ``table`` finds its rows by an index condition on ``column`` (the tenant
    scope), so no tenant's page reads another's rows. Fails when the plan does not read ``table``."""
    word = re.compile(rf"\b{re.escape(column)}\b")
    scans = [n for n in nodes(plan) if n.get("Relation Name") == table]
    assert scans, f"the plan does not read {table}\n{render(plan)}"
    for scan in scans:
        conds = [
            n.get("Index Cond", "") for n in nodes(scan) if n is scan or "Relation Name" not in n
        ]
        assert any(word.search(c) for c in conds), f"{table}.{column}\n{render(plan)}"


def scanned(node: dict[str, Any]) -> int:
    """The most rows any node of an ``EXPLAIN (ANALYZE, FORMAT JSON)`` plan read or threw away by
    its filter: what a bounded page must stay far under."""
    own = int(node.get("Actual Rows", 0)) + int(node.get("Rows Removed by Filter", 0))
    return max([own, *(scanned(child) for child in node.get("Plans", []))])


def rows_read(node: dict[str, Any], relation: str) -> int:
    """The rows the scans of ``relation`` read in all (kept and filtered out, times the node's
    loops): an index scan that filters every row still "uses the index" and reads the table."""
    own = 0
    if node.get("Relation Name") == relation:
        kept = int(node.get("Actual Rows", 0)) + int(node.get("Rows Removed by Filter", 0))
        own = kept * int(node.get("Actual Loops", 1))
    return own + sum(rows_read(child, relation) for child in node.get("Plans", []))


def buffers_touched(plan: dict[str, Any]) -> int:
    """Shared buffers hit or read, from the root of ``EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)``
    (a node's counts include its children's): a bound on a page's work, independent of timing."""
    return int(plan.get("Shared Hit Blocks", 0)) + int(plan.get("Shared Read Blocks", 0))


# --- the coverage report (--plan-coverage-out) ----------------------------------------------

_ERROR_KEY = "plan_coverage_error"


class PlanCoverageWriter:
    """Writes :data:`COVERAGE_SINK` to ``<prefix>.<worker id or main>.json`` at session end.

    A write that fails fails the session. An xdist worker cannot set the run's exit status, so
    it hands the error to the controller in ``workeroutput`` (pytest-xdist sends that dict with
    its ``workerfinished`` event); the controller collects it in ``pytest_testnodedown``.
    """

    def __init__(self, prefix: Path) -> None:
        self.prefix = prefix
        self.errors: list[str] = []

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node: Any, error: object) -> None:
        message = getattr(node, "workeroutput", {}).get(_ERROR_KEY)
        if message:
            self.errors.append(str(message))

    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        config = session.config
        worker = getattr(config, "workerinput", {}).get("workerid", "main")
        path = Path(f"{self.prefix}.{worker}.json")
        try:
            path.write_text(json.dumps(COVERAGE_SINK or [], indent=1), encoding="utf-8")
        except OSError as exc:
            self.errors.append(f"plan coverage: cannot write {path}: {exc}")
        if not self.errors:
            return
        if hasattr(config, "workeroutput"):
            config.workeroutput[_ERROR_KEY] = "; ".join(self.errors)
            return
        sys.stderr.write("\n".join(self.errors) + "\n")
        session.exitstatus = pytest.ExitCode.INTERNAL_ERROR


def enable_coverage(prefix: Path) -> PlanCoverageWriter:
    """Start recording explained statements; register the returned plugin to write them."""
    global COVERAGE_SINK
    COVERAGE_SINK = []
    return PlanCoverageWriter(prefix)
