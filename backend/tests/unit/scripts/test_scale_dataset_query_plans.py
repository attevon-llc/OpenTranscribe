"""Every statement of the ``scale_dataset`` ``*_queries.py`` modules is planned. Needs Postgres.

Same rules as ``test_operator_script_query_plans``: a lookup by key must be served by an index
(``enable_seqscan = off``, no sequential scan left); a whole-table read by design (a regex over
every email, the dataset's cleanup deletes) runs in the planner's natural mode and must still
compile without JIT or a spill. The maintenance-database statements (``CREATE``/``DROP DATABASE``,
``ANALYZE``) cannot be explained, so their text is asserted on a recording connection. Every test
is rolled back; the seed test shares the one xdist group the other seed tests use.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from contextlib import suppress
from typing import Any
from typing import cast

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from app_plan import index_scans
from app_plan import render
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine
from sqlalchemy.exc import NoResultFound

from app.scripts.scale_dataset import build_queries
from app.scripts.scale_dataset import clean_queries
from app.scripts.scale_dataset import cli_queries
from app.scripts.scale_dataset import export_seed_queries
from app.scripts.scale_dataset import pg_synthetic_queries as pg
from app.scripts.scale_dataset import snapshots_queries
from app.scripts.scale_dataset import verify_queries
from app.scripts.scale_dataset import writers_pg_queries
from app.scripts.scale_dataset.pg_governance_queries import seed_activity_only
from app.scripts.scale_dataset.pg_governance_queries import seed_all

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("scale_dataset_seed")]

_EMAIL_RE = "^nobody-[0-9]+@loadtest[.]invalid$"
_TINY = pg.Shape(
    users=24,
    files=600,
    heavy_user_files=120,
    speakers_per_file=3,
    segments_per_file=4,
    tasks_per_file=1,
    profiles=60,
    tags=10,
    tags_per_file=2,
    orgs=2,
    holds=4,
    hold_files=10,
    collections=60,
    collection_members=200,
    collection_shares=4,
    clusters=4,
    cluster_members=8,
    matches=10,
    hidden=6,
    conversations=60,
    messages=240,
    comments=0,
    user_tags=0,
    waveform_pm=0,
)


class _SameConnectionEngine:
    """An ``Engine`` stand-in whose every ``begin``/``connect`` is the test's own connection."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    @contextmanager
    def begin(self):
        yield self._conn

    @contextmanager
    def connect(self):
        yield self._conn


class _Recorder:
    """Records the text of every statement it is asked to run."""

    def __init__(self) -> None:
        self.statements: list[str] = []
        self.conn = cast(Connection, self)
        self.engine = cast(Engine, self)

    def execute(self, clause: Any, params: Any = None) -> None:
        self.statements.append(str(clause))

    def execution_options(self, **_kw: Any) -> _Recorder:
        return self

    def __enter__(self) -> _Recorder:
        return self

    def __exit__(self, *_exc: Any) -> None:
        return None

    def connect(self) -> _Recorder:
        return self


def _plans(db, call: Callable[[], Any], *, forced: bool) -> list[dict[str, Any]]:
    captured = capture(db, call)
    assert captured, "the query function issued no statement"
    return [app_explain(db, c, forced=forced) for c in captured]


def _unserved(db, call: Callable[[], Any]) -> list[str]:
    """The plans of ``call`` that read no index; a sequential scan fails with its plan."""
    plans = _plans(db, call, forced=True)
    for plan in plans:
        assert_no_seq_scan(plan)
    return [render(p) for p in plans if not index_scans(p)]


def _if_any(call: Callable[[], Any]) -> Callable[[], None]:
    """``call`` with the "no such row" an empty table raises set aside; the statement still ran."""

    def run() -> None:
        with suppress(NoResultFound):
            call()

    return run


def _engine(conn: Any) -> Engine:
    return cast(Engine, _SameConnectionEngine(conn))


_EMAIL = "x-1@loadtest.invalid"


def _unstamped(table: str) -> Callable[[Any], Any]:
    return lambda c: verify_queries.count_unstamped(c, table, _EMAIL_RE)


#: name -> call(conn): lookups by key.
KEYED_CALLS: dict[str, Callable[[Any], Any]] = {
    "count_users_with_email": lambda c: build_queries.count_users_with_email(c, _EMAIL),
    "user_id_by_email": lambda c: _if_any(lambda: cli_queries.user_id_by_email(c, _EMAIL))(),
    "completed_files_page": lambda c: export_seed_queries.completed_files_page(c, 0, None, 10),
    "speaker_rows": lambda c: export_seed_queries.speaker_rows(c, [1, 2]),
    "segment_rows": lambda c: export_seed_queries.segment_rows(c, [1, 2]),
}

#: name -> call(conn): regex or join scans over a dataset's accounts, tooling reads by design.
SCAN_CALLS: dict[str, Callable[[Any], Any]] = {
    "alembic_head": lambda c: build_queries.alembic_head(c),
    "first_completed_file_uuid": lambda c: _if_any(
        lambda: cli_queries.first_completed_file_uuid(c, _EMAIL)
    )(),
    "dataset_file_uuids": lambda c: verify_queries.dataset_file_uuids(c, _EMAIL_RE),
    "count_sessions": lambda c: snapshots_queries.count_sessions(c, "no_such_database"),
    "database_exists": lambda c: snapshots_queries.database_exists(c, "no_such_database"),
    **{f"count_unstamped_{t}": _unstamped(t) for t in verify_queries.STAMPED_TABLES},
}


@pytest.mark.parametrize("name", sorted(KEYED_CALLS))
def test_a_lookup_by_key_uses_an_index(db_session, name):
    conn = db_session.connection()
    assert _unserved(db_session, lambda: KEYED_CALLS[name](conn)) == []


@pytest.mark.parametrize("name", sorted(SCAN_CALLS))
def test_a_tooling_scan_compiles_without_jit_or_spill(db_session, name):
    conn = db_session.connection()
    assert len(_plans(db_session, lambda: SCAN_CALLS[name](conn), forced=False)) >= 1


#: name -> call(engine): the dataset cleanup deletes, one bounded batch per table.
CLEAN_CALLS: dict[str, Callable[[Engine], Any]] = {
    "delete_run_tables": lambda e: clean_queries.delete_run_tables(e, _EMAIL_RE),
    "delete_run_tables_above_ranges": lambda e: clean_queries.delete_run_tables(
        e, _EMAIL_RE, {"media_file": [1, 1]}
    ),
    "delete_memberships": lambda e: clean_queries.delete_memberships(e, _EMAIL_RE),
    "delete_users": lambda e: clean_queries.delete_users(e, _EMAIL_RE),
    "delete_organizations": lambda e: clean_queries.delete_organizations(e, "nobody"),
    "user_ids": lambda e: clean_queries.user_ids(e, _EMAIL_RE),
}


@pytest.mark.parametrize("name", sorted(CLEAN_CALLS))
def test_a_cleanup_statement_compiles_and_touches_nothing_for_an_unknown_dataset(db_session, name):
    engine = _engine(db_session.connection())
    plans = _plans(db_session, lambda: CLEAN_CALLS[name](engine), forced=False)
    assert len(plans) >= 1
    assert clean_queries.delete_users(engine, _EMAIL_RE) == 0


def test_the_activity_seed_reads_back_the_seeded_bases(db_session):
    conn = db_session.connection()
    seed_all(conn, _TINY, "plan1337", "x-not-a-real-hash")
    plans = _plans(db_session, lambda: seed_activity_only(conn, _TINY, "plan1337"), forced=False)
    assert len(plans) >= 3, "the lookup of perf-1, of the first file and of existing comments"


def test_database_statements_quote_their_identifiers():
    rec = _Recorder()
    snapshots_queries.create_database_from_template(rec.conn, "a_snap_n", 'Odd"db')
    snapshots_queries.drop_database(rec.conn, "a")
    assert rec.statements == [
        'CREATE DATABASE "a_snap_n" TEMPLATE "Odd""db"',
        'DROP DATABASE "a"',
    ]


def test_analyze_runs_one_statement_per_table_outside_a_transaction():
    rec = _Recorder()
    writers_pg_queries.analyze_tables(rec.engine, ["user", "media_file"])
    assert rec.statements == ['ANALYZE "user"', 'ANALYZE "media_file"']
