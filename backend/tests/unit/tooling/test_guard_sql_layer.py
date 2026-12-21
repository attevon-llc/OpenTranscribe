"""Tests for ``scripts/guards/check_sql_layer.py`` (SQL, execution and connections stay in the layer)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.support._guard_harness import REPO
from tests.unit.support._guard_harness import load_guard
from tests.unit.support._guard_harness import make_tree
from tests.unit.support._guard_harness import record_baseline
from tests.unit.support._guard_harness import run_guard

guard = load_guard("check_sql_layer")

TEXT = "from sqlalchemy import text\n\n\ndef f(db):\n    return text('select 1')\n"
OFFSET_CALL = "from sqlalchemy import select\n\n\ndef f(n):\n    return select(1).offset(n)\n"


def _count(source: str, rel: str) -> dict[str, int]:
    counts: dict[str, int] = guard.count_rules(source, rel)
    return counts


@pytest.mark.unit
def test_text_outside_the_layer_is_one_finding_and_inside_is_none() -> None:
    assert _count(TEXT, "backend/app/services/x.py") == {"text": 1}
    assert _count(TEXT, "backend/app/services/x_queries.py") == {}


@pytest.mark.unit
def test_models_may_use_text_for_schema_expressions_only() -> None:
    assert _count(TEXT, "backend/app/models/m.py") == {}
    offset = "Q = 'SELECT 1 OFFSET :n'\n"
    assert _count(offset, "backend/app/models/m.py") == {"offset": 1}


@pytest.mark.unit
def test_a_text_function_that_is_not_sqlalchemy_is_not_counted() -> None:
    src = "from PIL import ImageDraw\n\n\ndef f(d):\n    ImageDraw.text(d, 'x')\n"
    assert _count(src, "backend/app/services/x.py") == {}


@pytest.mark.unit
def test_exec_driver_sql_counts_as_text() -> None:
    src = "from sqlalchemy import Connection\n\n\ndef f(c):\n    c.exec_driver_sql('select 1')\n"
    assert _count(src, "backend/app/services/x.py") == {"text": 1}


@pytest.mark.unit
def test_offset_call_counts_in_the_layer_but_offset_zero_does_not() -> None:
    assert _count(OFFSET_CALL, "backend/app/services/x_queries.py") == {"offset": 1}
    zero = OFFSET_CALL.replace("offset(n)", "offset(0)")
    assert _count(zero, "backend/app/services/x_queries.py") == {}


@pytest.mark.unit
def test_offset_in_a_sql_string_counts_and_prose_does_not() -> None:
    sql = "Q = 'SELECT id FROM t LIMIT 5 OFFSET :limit'\n"
    assert _count(sql, "backend/app/services/x_queries.py") == {"offset": 1}
    fence = "Q = 'SELECT id FROM t OFFSET 0'\n"
    assert _count(fence, "backend/app/services/x_queries.py") == {}
    prose = "MSG = 'offset 5 chars into the buffer'\n"
    assert _count(prose, "backend/app/services/x.py") == {}
    doc = '"""Pages with OFFSET :n are banned."""\n'
    assert _count(doc, "backend/app/services/x.py") == {}


@pytest.mark.unit
def test_orm_query_outside_the_layer_counts_and_a_call_into_a_repository_does_not() -> None:
    orm = "from sqlalchemy.orm import Session\n\n\ndef f(db):\n    return db.query(1).all()\n"
    assert _count(orm, "backend/app/tasks/t.py") == {"orm_query": 1}
    via_repo = (
        "from sqlalchemy.orm import Session\n"
        "from app.services.accounts.user_queries import find_users\n\n\n"
        "def f(db):\n    return db.execute(find_users(db))\n"
    )
    assert _count(via_repo, "backend/app/tasks/t.py") == {}
    raw = via_repo.replace("find_users(db)", "build(db)").replace(
        "from app.services.accounts.user_queries import find_users", "from app.x import build"
    )
    assert _count(raw, "backend/app/tasks/t.py") == {"execute": 1}


@pytest.mark.unit
def test_session_get_of_a_model_counts_but_dict_get_does_not() -> None:
    model = (
        "from sqlalchemy.orm import Session\nfrom app.models.user import User\n\n\n"
        "def f(db):\n    return db.get(User, 1)\n"
    )
    assert _count(model, "backend/app/auth/a.py") == {"orm_query": 1}
    plain = "from sqlalchemy.orm import Session\n\n\ndef f(d):\n    return d.get('k', 1)\n"
    assert _count(plain, "backend/app/auth/a.py") == {}


@pytest.mark.unit
def test_query_in_a_module_that_imports_no_database_is_not_counted() -> None:
    assert _count("def f(r):\n    return r.query('x')\n", "backend/app/utils/u.py") == {}


@pytest.mark.unit
def test_core_builder_counts_outside_the_layer_only() -> None:
    src = "from sqlalchemy import select\n\n\ndef f(m):\n    return select(m)\n"
    assert _count(src, "backend/app/services/x.py") == {"core_builder": 1}
    assert _count(src, "backend/app/services/x_queries.py") == {}
    assert _count(src, "backend/app/services/repository/x.py") == {}


@pytest.mark.unit
def test_create_engine_outside_the_engine_modules_counts_everywhere() -> None:
    src = "from sqlalchemy import create_engine\n\n\ndef f(u):\n    return create_engine(u)\n"
    assert _count(src, "backend/app/services/s.py") == {"connection": 1}
    assert _count(src, "backend/app/db/roles.py") == {"connection": 1}
    assert _count(src, "backend/app/db/base.py") == {}


@pytest.mark.unit
def test_driver_connection_attribute_counts() -> None:
    src = "def f(conn):\n    return conn.connection.driver_connection\n"
    assert _count(src, "backend/app/services/s.py") == {"connection": 1}


@pytest.mark.unit
def test_clean_tree_passes_with_an_empty_baseline(tmp_path: Path) -> None:
    root = make_tree(tmp_path, {"backend/app/services/ok.py": "x = 1\n"})
    assert run_guard(guard, root, tmp_path / "b.txt") == 0


@pytest.mark.unit
def test_a_new_site_fails_and_the_key_is_path_and_rule(tmp_path: Path) -> None:
    root = make_tree(tmp_path, {"backend/app/services/x.py": TEXT})
    assert guard.scan(root) == {"backend/app/services/x.py (text)": 1}
    assert run_guard(guard, root, tmp_path / "b.txt") == 1


@pytest.mark.unit
def test_shrink_fails_until_tightened_and_growth_fails(tmp_path: Path) -> None:
    two = TEXT + "\n\ndef g(db):\n    return text('select 2')\n"
    root = make_tree(tmp_path, {"backend/app/services/x.py": two})
    baseline = tmp_path / "b.txt"
    record_baseline(
        guard, root, baseline, "pre-existing SQL outside the repository layer, planted by the test"
    )
    assert run_guard(guard, root, baseline) == 0

    (root / "backend/app/services/x.py").write_text(TEXT, encoding="utf-8")
    assert run_guard(guard, root, baseline) == 1  # loosened baseline
    assert run_guard(guard, root, baseline, "--tighten") == 0
    assert baseline.read_text(encoding="utf-8").split("\t")[1] == "1"

    (root / "backend/app/services/x.py").write_text(two, encoding="utf-8")
    assert run_guard(guard, root, baseline) == 1  # grew past the baseline


@pytest.mark.unit
def test_stale_entry_fails_and_tighten_removes_it(tmp_path: Path) -> None:
    root = make_tree(tmp_path, {"backend/app/services/x.py": TEXT})
    baseline = tmp_path / "b.txt"
    record_baseline(
        guard, root, baseline, "pre-existing SQL outside the repository layer, planted by the test"
    )
    (root / "backend/app/services/x.py").write_text("x = 1\n", encoding="utf-8")
    assert run_guard(guard, root, baseline) == 1
    assert run_guard(guard, root, baseline, "--tighten") == 0
    assert baseline.read_text(encoding="utf-8") == ""


@pytest.mark.unit
def test_unparseable_file_fails_closed(tmp_path: Path) -> None:
    root = make_tree(tmp_path, {"backend/app/services/broken.py": "def (:\n"})
    assert run_guard(guard, root, tmp_path / "b.txt") == 2


# One module per site kind the six rules look for; each must pass the text prefilter.
PLANTED_SITES = {
    "orm_query": "from sqlalchemy.orm import Session\n\n\ndef f(db: Session):\n    return db.query(1)\n",
    "orm_get": (
        "from sqlalchemy.orm import Session\nfrom app.models.file import MediaFile\n\n\ndef f(db):\n    return db.get(MediaFile, 1)\n"
    ),
    "builder": "from sqlalchemy import select\n\n\ndef f():\n    return select(1)\n",
    "builder_alias": "from sqlalchemy import insert as ins\n\n\ndef f():\n    return ins(1)\n",
    "module_builder": "import sqlalchemy as sa\n\n\ndef f():\n    return sa.delete(1)\n",
    "text": TEXT,
    "exec_driver_sql": "import sqlalchemy\n\n\ndef f(c):\n    return c.exec_driver_sql('x')\n",
    "execute": "from app import db\n\n\ndef f(s):\n    return s.execute(1)\n",
    "execute_relative": "from ..db import session\n\n\ndef f(s):\n    return s.scalars(1)\n",
    "execute_stream": "import asyncpg\n\n\nasync def f(s):\n    return await s.stream(1)\n",
    "scalar": "import psycopg\n\n\ndef f(s):\n    return s.scalar(1)\n",
    "engine": "from sqlalchemy import create_engine\n\n\ndef f():\n    return create_engine('x')\n",
    "async_engine": (
        "from sqlalchemy.ext.asyncio import create_async_engine as mk\n\n\ndef f():\n    return mk('x')\n"
    ),
    "driver_connect": "import psycopg2\n\n\ndef f():\n    return psycopg2.connect('x')\n",
    "pool": (
        "from psycopg2 import pool\n\n\ndef f():\n    return pool.ThreadedConnectionPool(1, 2)\n"
    ),
    "asyncpg_pool": "import asyncpg\n\n\nasync def f():\n    return await asyncpg.create_pool('x')\n",
    "driver_connection": "def f(c):\n    return c.driver_connection\n",
    "offset_call": OFFSET_CALL,
    "offset_string": "def f():\n    return 'SELECT 1 OFFSET 20'\n",
}


@pytest.mark.unit
@pytest.mark.parametrize("kind", sorted(PLANTED_SITES))
def test_prefilter_keeps_every_planted_site_kind(kind: str) -> None:
    source = PLANTED_SITES[kind]
    assert _count(source, "backend/app/services/planted.py"), "the planted source must be a site"
    assert guard.may_hold_site(source)


@pytest.mark.unit
def test_prefilter_drops_a_module_without_any_database_word() -> None:
    assert not guard.may_hold_site("def f(d):\n    return d.get(1, 2)\n")


@pytest.mark.unit
def test_prefilter_never_hides_a_site_of_the_real_tree() -> None:
    paths = sorted((REPO / "backend" / "app").rglob("*.py"))
    hidden = []
    for path in paths:
        source = path.read_text(encoding="utf-8")
        rel = path.relative_to(REPO).as_posix()
        if not guard.may_hold_site(source) and _count(source, rel):
            hidden.append(rel)
    assert len(paths) > 100
    assert hidden == []


@pytest.mark.unit
def test_real_repo_matches_committed_baseline(monkeypatch: pytest.MonkeyPatch) -> None:
    walked: list[str] = []
    count_rules = guard.count_rules

    def spy(source: str, rel: str, tree: object = None) -> dict[str, int]:
        walked.append(rel)
        counts: dict[str, int] = count_rules(source, rel, tree)
        return counts

    monkeypatch.setattr(guard, "count_rules", spy)
    # The spy lives in this process, so scan here and not in pool workers.
    monkeypatch.setenv("OT_AUDIT_WORKERS", "1")
    assert guard.main(["--root", str(REPO)]) == 0
    # The prefilter is what keeps the scan cheap (15.8 s CPU without it, 8.4 s with it, measured
    # 2026-12-12). A CPU-seconds budget failed under full-suite load (13.5 s on wave D, 5.8 s
    # alone), so the walk itself is counted: 895 of 1,959 modules on 2026-12-18. A regression to
    # walking every module fails this on any host.
    modules = list(guard._ast_scan.python_files(REPO, guard.APP_DIR))
    assert walked, "the scan walked no module: the prefilter or the spy is broken"
    assert len(walked) <= 0.6 * len(modules), f"walked {len(walked)} of {len(modules)} modules"


@pytest.mark.unit
def test_empty_reports_the_baselined_finding_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_tree(tmp_path, {"backend/app/services/x.py": TEXT})
    baseline = tmp_path / "b.txt"
    record_baseline(
        guard, root, baseline, "pre-existing SQL outside the repository layer, planted by the test"
    )
    before = baseline.read_text(encoding="utf-8")
    assert run_guard(guard, root, baseline) == 0
    capsys.readouterr()
    assert run_guard(guard, root, baseline, "--empty") == 1
    captured = capsys.readouterr()
    assert "new violation" in captured.out + captured.err
    assert baseline.read_text(encoding="utf-8") == before
