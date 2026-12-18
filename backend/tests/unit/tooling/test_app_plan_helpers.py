"""``tests/app_plan.py`` with no database: plan readers, refusals, capture and the coverage sink.

Capture is driven through an in-memory SQLite session (it only exercises SQLAlchemy's events);
``app_explain`` through a fake connection that records what it was asked to run. The real
EXPLAIN against Postgres is ``test_app_plan_db.py`` (wave).
"""

from __future__ import annotations

import importlib
import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import app_plan
import pytest
from sqlalchemy import Column
from sqlalchemy import Integer
from sqlalchemy import create_engine
from sqlalchemy import select
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.orm import Session

from tests.fixtures.helpers import does_not_raise

pytestmark = pytest.mark.unit


def _doc(plan: dict[str, Any], **top: Any) -> list[tuple[Any]]:
    """The rows ``EXPLAIN (FORMAT JSON)`` returns through psycopg2: one row, one parsed list."""
    return [([{"Plan": plan, **top}],)]


# --- refusals --------------------------------------------------------------------------------


def test_a_json_plan_with_a_jit_section_is_refused():
    rows = _doc({"Node Type": "Seq Scan"}, JIT={"Functions": 4})
    with pytest.raises(app_plan.JitInPlanError, match="SELECT 1"):
        app_plan.check_no_jit(rows, "SELECT 1")


def test_a_text_plan_with_a_jit_line_is_refused():
    rows = [("Seq Scan on t  (cost=0.00..1.00 rows=1 width=4)",), ("JIT:",), ("  Functions: 2",)]
    with pytest.raises(app_plan.JitInPlanError):
        app_plan.check_no_jit(rows)


def test_a_plan_without_jit_passes():
    with does_not_raise("a plan with no JIT section, parsed or as JSON text, is accepted"):
        app_plan.check_no_jit(_doc({"Node Type": "Seq Scan"}, **{"Planning Time": 0.1}))
        app_plan.check_no_jit([('[{"Plan": {"Node Type": "Result"}}]',)])


@pytest.mark.parametrize(
    "rows",
    [
        [("Sort Method: external merge  Disk: 1024kB",)],
        [("Hash  Buckets: 1024  Batches: 8 (originally 1)  Memory Usage: 20kB",)],
        [("HashAggregate  Batches: 5  Memory Usage: 4145kB  Disk Usage: 3872kB",)],
        [("Buffers: shared hit=3, temp read=10 written=10",)],
        _doc({"Node Type": "Sort", "Sort Method": "external merge", "Sort Space Type": "Disk"}),
        _doc({"Node Type": "Hash Join", "Plans": [{"Node Type": "Hash", "Hash Batches": 4}]}),
        _doc({"Node Type": "Aggregate", "HashAgg Batches": 3, "Disk Usage": 900}),
        _doc({"Node Type": "Limit", "Temp Written Blocks": 12}),
        [('[{"Plan": {"Node Type": "Sort", "Sort Space Type": "Disk"}}]',)],
    ],
)
def test_a_plan_that_spilled_to_disk_is_refused(rows):
    with pytest.raises(app_plan.SpillInPlanError, match="SELECT 2"):
        app_plan.refuses_spill(rows, "SELECT 2")


@pytest.mark.parametrize(
    "rows",
    [
        [("Sort Method: quicksort  Memory: 25kB",)],
        [("Hash  Buckets: 1024  Batches: 1  Memory Usage: 9kB",)],
        _doc({"Node Type": "Sort", "Sort Method": "quicksort", "Sort Space Type": "Memory"}),
        _doc({"Node Type": "Hash Join", "Plans": [{"Node Type": "Hash", "Hash Batches": 1}]}),
        [],
    ],
)
def test_an_in_memory_plan_passes(rows):
    with does_not_raise("a sort or hash that stayed in memory is not a spill"):
        app_plan.refuses_spill(rows)


# --- readers ---------------------------------------------------------------------------------

_ANALYZED = {
    "Node Type": "Nested Loop",
    "Actual Rows": 10,
    "Actual Loops": 1,
    "Shared Hit Blocks": 7,
    "Shared Read Blocks": 3,
    "Plans": [
        {
            "Node Type": "Index Scan",
            "Relation Name": "media_file",
            "Index Name": "media_file_pkey",
            "Actual Rows": 5,
            "Rows Removed by Filter": 95,
            "Actual Loops": 2,
            "Shared Hit Blocks": 99,
        },
        {
            "Node Type": "Seq Scan",
            "Relation Name": "speaker",
            "Actual Rows": 40,
            "Actual Loops": 1,
        },
    ],
}


def test_scanned_is_the_largest_rows_read_or_filtered_by_one_node():
    assert app_plan.scanned(_ANALYZED) == 100
    assert app_plan.scanned({"Node Type": "Result"}) == 0


def test_rows_read_sums_kept_and_filtered_rows_times_loops_for_one_relation():
    assert app_plan.rows_read(_ANALYZED, "media_file") == 200
    assert app_plan.rows_read(_ANALYZED, "speaker") == 40
    assert app_plan.rows_read(_ANALYZED, "user") == 0


def test_buffers_are_hits_plus_reads_of_the_root_only():
    assert app_plan.buffers_touched(_ANALYZED) == 10
    assert app_plan.buffers_touched({}) == 0


_BITMAP = {
    "Node Type": "Bitmap Heap Scan",
    "Relation Name": "speaker_profile",
    "Recheck Cond": "(user_id = 7)",
    "Plans": [
        {
            "Node Type": "BitmapAnd",
            "Plans": [
                {
                    "Node Type": "Bitmap Index Scan",
                    "Index Name": "ix_speaker_profile_user",
                    "Index Cond": "(user_id = 7)",
                },
                {
                    "Node Type": "Bitmap Index Scan",
                    "Index Name": "ix_speaker_profile_state",
                    "Index Cond": "(voice_state = 'ok'::text)",
                },
            ],
        }
    ],
}


def test_a_bitmap_index_scan_takes_the_table_of_its_heap_scan():
    assert app_plan.index_scans(_BITMAP) == [
        ("ix_speaker_profile_user", "speaker_profile"),
        ("ix_speaker_profile_state", "speaker_profile"),
    ]
    assert app_plan.index_scans(_ANALYZED) == [("media_file_pkey", "media_file")]


def test_assert_index_used_names_the_index_or_any_index():
    app_plan.assert_index_used(_ANALYZED, "media_file_pkey")
    app_plan.assert_index_used(_BITMAP, "ix_speaker_profile_state")
    app_plan.assert_index_used(_BITMAP)
    with pytest.raises(AssertionError, match="Seq Scan on speaker"):
        app_plan.assert_index_used(_ANALYZED, "media_file_uuid_key")
    with pytest.raises(AssertionError):
        app_plan.assert_index_used({"Node Type": "Seq Scan", "Relation Name": "t"})


def test_assert_no_seq_scan_matches_the_exact_table():
    app_plan.assert_no_seq_scan(_ANALYZED, ["media_file", "speaker_profile"])
    app_plan.assert_no_seq_scan(_ANALYZED, "speak")
    with pytest.raises(AssertionError, match="speaker"):
        app_plan.assert_no_seq_scan(_ANALYZED, "speaker")
    with pytest.raises(AssertionError, match="speaker"):
        app_plan.assert_no_seq_scan(_ANALYZED, ("x", "speaker"))
    with pytest.raises(AssertionError):
        app_plan.assert_no_seq_scan(_ANALYZED)
    app_plan.assert_no_seq_scan(_BITMAP)


@pytest.mark.parametrize("node_type", ["Sort", "Incremental Sort"])
def test_assert_no_sort_refuses_either_sort_node(node_type):
    plan = {"Node Type": "Limit", "Plans": [{"Node Type": node_type, "Plans": [_BITMAP]}]}
    with pytest.raises(AssertionError, match=node_type):
        app_plan.assert_no_sort(plan)
    app_plan.assert_no_sort(_BITMAP)


def test_subplans_are_the_correlated_ones_not_init_plans():
    plan = {
        "Node Type": "Seq Scan",
        "Plans": [
            {
                "Node Type": "Result",
                "Parent Relationship": "InitPlan",
                "Subplan Name": "InitPlan 1",
            },
            {"Node Type": "Limit", "Parent Relationship": "SubPlan", "Subplan Name": "SubPlan 2"},
        ],
    }
    assert app_plan.subplans(plan) == ["SubPlan 2"]
    assert app_plan.subplans(_BITMAP) == []


def test_the_scope_column_must_be_an_index_condition_of_every_scan_of_the_table():
    app_plan.assert_scope_in_index_cond(_BITMAP, "speaker_profile", "user_id")
    by_index = {
        "Node Type": "Index Scan",
        "Relation Name": "collection",
        "Index Name": "ix_collection_org",
        "Index Cond": "(organization_id = 3)",
        "Filter": "(user_id = 9)",
    }
    app_plan.assert_scope_in_index_cond(by_index, "collection", "organization_id")
    with pytest.raises(AssertionError, match="collection.user_id"):
        app_plan.assert_scope_in_index_cond(by_index, "collection", "user_id")
    with pytest.raises(AssertionError, match="speaker.user_id"):
        app_plan.assert_scope_in_index_cond(_ANALYZED, "speaker", "user_id")
    with pytest.raises(AssertionError, match="does not read tag"):
        app_plan.assert_scope_in_index_cond(_ANALYZED, "tag", "user_id")
    with pytest.raises(AssertionError):
        app_plan.assert_scope_in_index_cond(_BITMAP, "speaker_profile", "user")


def test_render_names_each_node_its_index_and_table():
    rendered = app_plan.render(_BITMAP)
    assert rendered.splitlines()[0].startswith("Bitmap Heap Scan on speaker_profile")
    assert "    Bitmap Index Scan using ix_speaker_profile_user [Index Cond: (user_id = 7)]" in (
        rendered.splitlines()
    )


# --- capture ---------------------------------------------------------------------------------


class _Base(DeclarativeBase):
    pass


class _Row(_Base):
    __tablename__ = "app_plan_row"
    id = Column(Integer, primary_key=True)


@pytest.fixture
def sqlite_session():
    engine = create_engine("sqlite://")
    _Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all([_Row(id=1), _Row(id=2)])
        session.flush()
        yield session
    engine.dispose()


def _old_execute_spy(db, call: Callable[[], object]) -> list[object]:
    """The capture the old plan helper used: a spy on ``Session.execute``."""
    captured: list[object] = []
    real = db.execute

    def spy(stmt, *a, **k):
        captured.append(stmt)
        return real(stmt, *a, **k)

    db.execute = spy
    try:
        call()
    finally:
        del db.execute
    return captured


def test_capture_sees_a_scalars_read_that_a_session_execute_spy_misses(sqlite_session):
    def read():
        return sqlite_session.scalars(select(_Row.id).where(_Row.id > 1)).all()

    assert _old_execute_spy(sqlite_session, read) == []
    captured = app_plan.capture(sqlite_session, read)

    assert [c.statement for c in captured] == [
        "SELECT app_plan_row.id \nFROM app_plan_row \nWHERE app_plan_row.id > ?"
    ]
    assert captured[0].parameters == (1,)
    assert captured[0].executemany is False


def test_capture_sees_orm_queries_flushes_and_skips_savepoints(sqlite_session):
    def work():
        sqlite_session.query(_Row).filter(_Row.id == 2).all()
        with sqlite_session.begin_nested():
            sqlite_session.add(_Row(id=3))
        return sqlite_session.get(_Row, 99)

    statements = [c.statement for c in app_plan.capture(sqlite_session, work)]

    assert len(statements) == 3, statements
    assert statements[0].startswith("SELECT app_plan_row.id")
    assert statements[1].startswith("INSERT INTO app_plan_row")
    assert "WHERE app_plan_row.id = ?" in statements[2]
    assert not any("SAVEPOINT" in s for s in statements)


def test_capture_stops_listening_when_the_call_raises(sqlite_session):
    def boom():
        sqlite_session.scalar(select(_Row.id).limit(1))
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        app_plan.capture(sqlite_session, boom)
    after = app_plan.capture(sqlite_session, lambda: None)
    assert after == []


# --- app_explain against a recording connection ----------------------------------------------


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows


class _FakeConn:
    def __init__(self, rows, *, fail: bool = False):
        self.rows = rows
        self.fail = fail
        self.ran: list[tuple[str, Any]] = []
        self.rolled_back = 0
        self.dialect = SimpleNamespace(
            identifier_preparer=SimpleNamespace(quote=lambda n: f'"{n}"')
        )

    def begin_nested(self):
        conn = self

        class _Savepoint:
            def rollback(self):
                conn.rolled_back += 1

        return _Savepoint()

    def exec_driver_sql(self, sql, params=None):
        self.ran.append((sql, params))
        if sql.startswith("EXPLAIN"):
            if self.fail:
                raise RuntimeError("permission denied")
            return _Result(self.rows)
        return _Result([])

    def execute(self, clause, params=None):
        self.ran.append((str(clause), params))
        return _Result([])


class _FakeDb:
    def __init__(self, conn):
        self._conn = conn

    def connection(self):
        return self._conn


_PLAN = {"Node Type": "Index Scan", "Relation Name": "t", "Index Name": "t_pkey"}


@pytest.fixture
def sink(monkeypatch):
    seen: list[dict[str, str]] = []
    monkeypatch.setattr(app_plan, "COVERAGE_SINK", seen)
    return seen


def test_app_explain_runs_as_the_request_role_inside_a_rolled_back_savepoint(monkeypatch, sink):
    monkeypatch.setattr(app_plan, "APP_ROLE", "ot_app")
    monkeypatch.setattr(app_plan, "APP_ROLE_SETTINGS", (("jit", "off"),))
    conn = _FakeConn(_doc(_PLAN))
    stmt = app_plan.Captured("SELECT * FROM t WHERE id = %(id)s", {"id": 4})

    plan = app_plan.app_explain(_FakeDb(conn), stmt, analyze=True, buffers=True, forced=True)

    assert plan == _PLAN
    assert conn.ran == [
        ('SET LOCAL ROLE "ot_app"', None),
        ("SELECT set_config(:n, :v, true)", {"n": "jit", "v": "off"}),
        ("SET LOCAL enable_seqscan = off", None),
        ("EXPLAIN (FORMAT JSON, ANALYZE, BUFFERS) SELECT * FROM t WHERE id = %(id)s", {"id": 4}),
    ]
    assert conn.rolled_back == 1
    assert sink == [{"text": stmt.statement, "node": sink[0]["node"]}]
    assert "test_app_explain_runs_as_the_request_role" in sink[0]["node"]


def test_app_explain_without_a_role_or_options_explains_as_the_connecting_role(monkeypatch, sink):
    monkeypatch.setattr(app_plan, "APP_ROLE", None)
    monkeypatch.setattr(app_plan, "APP_ROLE_SETTINGS", ())
    conn = _FakeConn([(json.dumps([{"Plan": _PLAN}]),)])
    stmt = app_plan.Captured("INSERT INTO t VALUES (%(v)s)", [{"v": 1}, {"v": 2}], True)

    assert app_plan.app_explain(_FakeDb(conn), stmt) == _PLAN
    assert conn.ran == [("EXPLAIN (FORMAT JSON) INSERT INTO t VALUES (%(v)s)", {"v": 1})]


def test_app_explain_rolls_back_when_the_explain_fails_and_records_nothing(monkeypatch, sink):
    monkeypatch.setattr(app_plan, "APP_ROLE", None)
    conn = _FakeConn([], fail=True)
    with pytest.raises(RuntimeError, match="permission denied"):
        app_plan.app_explain(_FakeDb(conn), app_plan.Captured("SELECT 1", {}))
    assert conn.rolled_back == 1
    assert sink == []


@pytest.mark.parametrize(
    ("rows", "error"),
    [
        (_doc(_PLAN, JIT={"Functions": 2}), app_plan.JitInPlanError),
        (_doc({**_PLAN, "Sort Space Type": "Disk"}), app_plan.SpillInPlanError),
    ],
)
def test_app_explain_refuses_jit_and_spills(monkeypatch, sink, rows, error):
    monkeypatch.setattr(app_plan, "APP_ROLE", None)
    with pytest.raises(error):
        app_plan.app_explain(_FakeDb(_FakeConn(rows)), app_plan.Captured("SELECT 1", {}))
    assert sink == []


def test_explain_last_explains_the_last_statement_and_refuses_none(monkeypatch):
    first, last = app_plan.Captured("SELECT 1", {}), app_plan.Captured("SELECT 2", {})
    explained: list[tuple[app_plan.Captured, dict[str, bool]]] = []

    def fake_explain(db, captured, **options):
        explained.append((captured, options))
        return _PLAN

    monkeypatch.setattr(app_plan, "capture", lambda db, call: [first, last])
    monkeypatch.setattr(app_plan, "app_explain", fake_explain)
    assert app_plan.explain_last(None, lambda: None, forced=True) == _PLAN
    assert explained == [(last, {"forced": True})]

    monkeypatch.setattr(app_plan, "capture", lambda db, call: [])
    with pytest.raises(AssertionError, match="issued no statement"):
        app_plan.explain_last(None, lambda: None)


# --- the coverage report ---------------------------------------------------------------------


def _session(config: Any) -> Any:
    return SimpleNamespace(config=config, exitstatus=pytest.ExitCode.OK)


def test_enable_coverage_starts_an_empty_sink_and_the_writer_writes_it(monkeypatch, tmp_path):
    monkeypatch.setattr(app_plan, "COVERAGE_SINK", None)
    writer = app_plan.enable_coverage(tmp_path / "cov")
    assert app_plan.COVERAGE_SINK == []
    app_plan.COVERAGE_SINK.append({"text": "SELECT 1", "node": "t.py::test_a"})
    session = _session(SimpleNamespace())

    writer.pytest_sessionfinish(session)

    written = json.loads((tmp_path / "cov.main.json").read_text(encoding="utf-8"))
    assert written == [{"text": "SELECT 1", "node": "t.py::test_a"}]
    assert session.exitstatus == pytest.ExitCode.OK


def test_a_worker_writes_its_own_file(monkeypatch, tmp_path):
    monkeypatch.setattr(app_plan, "COVERAGE_SINK", [{"text": "SELECT 2", "node": "n"}])
    config = SimpleNamespace(workerinput={"workerid": "gw3"}, workeroutput={})
    app_plan.PlanCoverageWriter(tmp_path / "cov").pytest_sessionfinish(_session(config))
    assert json.loads((tmp_path / "cov.gw3.json").read_text(encoding="utf-8"))[0]["text"] == (
        "SELECT 2"
    )
    assert config.workeroutput == {}


def test_a_write_failure_fails_the_session(monkeypatch, tmp_path):
    monkeypatch.setattr(app_plan, "COVERAGE_SINK", [])
    session = _session(SimpleNamespace())
    app_plan.PlanCoverageWriter(tmp_path / "missing" / "cov").pytest_sessionfinish(session)
    assert session.exitstatus == pytest.ExitCode.INTERNAL_ERROR


def test_a_workers_write_failure_reaches_the_controller_and_fails_the_session(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(app_plan, "COVERAGE_SINK", [])
    worker_config = SimpleNamespace(workerinput={"workerid": "gw0"}, workeroutput={})
    worker_session = _session(worker_config)
    app_plan.PlanCoverageWriter(Path(tmp_path / "missing" / "cov")).pytest_sessionfinish(
        worker_session
    )
    assert worker_session.exitstatus == pytest.ExitCode.OK
    assert "cannot write" in worker_config.workeroutput["plan_coverage_error"]

    controller = app_plan.PlanCoverageWriter(tmp_path / "cov")
    controller.pytest_testnodedown(SimpleNamespace(workeroutput=worker_config.workeroutput), None)
    controller.pytest_testnodedown(SimpleNamespace(workeroutput={}), None)
    session = _session(SimpleNamespace())
    controller.pytest_sessionfinish(session)

    assert (tmp_path / "cov.main.json").is_file()
    assert session.exitstatus == pytest.ExitCode.INTERNAL_ERROR


def test_importing_it_as_tests_app_plan_is_refused():
    with pytest.raises(ImportError, match="import this module as `app_plan`"):
        importlib.import_module("tests.app_plan")
