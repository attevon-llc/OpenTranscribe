"""Tests for ``scripts/guards/check_query_bounds.py`` (total order, bounded read, no query per row)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from tests.unit._guard_harness import REPO
from tests.unit._guard_harness import load_guard
from tests.unit._guard_harness import make_tree
from tests.unit._guard_harness import record_baseline
from tests.unit._guard_harness import run_guard

guard = load_guard("check_query_bounds")

HEAD = "from sqlalchemy import select\nfrom app.models.file import MediaFile\n\n\ndef f(db, n):\n"
REL = "backend/app/services/x_queries.py"


def _count(body: str, rel: str = REL, head: str = HEAD) -> dict[str, int]:
    counts: dict[str, int] = guard.count_rules(head + body, rel)
    return counts


@pytest.mark.unit
@pytest.mark.parametrize(
    "body",
    [
        "    return db.execute(select(MediaFile).limit(n)).scalars().all()\n",
        "    return db.execute(select(MediaFile).order_by(MediaFile.created_at).limit(n))\n",
        "    return db.execute(select(MediaFile).order_by(MediaFile.created_at.desc()).offset(n))\n",
        "    stmt = select(MediaFile).where(MediaFile.id > 3)\n"
        "    stmt = stmt.limit(n)\n"
        "    return db.execute(stmt)\n",
        "    return db.query(MediaFile).filter(MediaFile.id > 3).limit(n).all()\n",
        "    return db.execute(select(MediaFile).order_by(MediaFile.seq).limit(n))\n",
    ],
)
def test_a_page_without_a_unique_key_in_its_order_is_a_finding(body: str) -> None:
    assert _count(body) == {"unordered_page": 1}


@pytest.mark.unit
@pytest.mark.parametrize(
    "body",
    [
        "    return db.execute(select(MediaFile).order_by(MediaFile.id).limit(n))\n",
        "    return db.execute(select(MediaFile).order_by(MediaFile.uuid.desc()).limit(n))\n",
        "    return db.execute(select(MediaFile).order_by(MediaFile.created_at.desc(), MediaFile.id.desc()).limit(n))\n",
        "    return db.execute(select(MediaFile).order_by(*ks.order_by()).limit(n))\n",
        "    stmt = select(MediaFile).order_by(MediaFile.id)\n    return db.execute(stmt.limit(n))\n",
        "    return db.execute(select(MediaFile).order_by(func.random()).limit(n))\n",
        "    return db.execute(select(1).where(MediaFile.id == n).limit(1)).first()\n",
        "    return db.query(MediaFile).order_by(desc(MediaFile.id)).limit(n).all()\n",
        "    return db.execute(select(LiveSessionCheckpoint).order_by(LiveSessionCheckpoint.seq).limit(n))\n",
        "    return len(items[:n])\n",
    ],
)
def test_a_page_with_a_unique_key_or_a_probe_is_clean(body: str) -> None:
    assert _count(body) == {}


@pytest.mark.unit
def test_a_limit_judged_through_a_variable_is_counted_once() -> None:
    body = (
        "    stmt = select(MediaFile).limit(n)\n"
        "    first = db.execute(stmt).scalars().first()\n"
        "    return db.execute(stmt).scalars().all(), first\n"
    )
    assert _count(body) == {"unordered_page": 1}


@pytest.mark.unit
def test_a_non_model_query_call_is_not_a_statement() -> None:
    body = "    return client.query({'size': n}).limit(n).all()\n"
    assert _count(body, head="def f(client, n):\n") == {}


@pytest.mark.unit
@pytest.mark.parametrize(
    "body",
    [
        "    return db.execute(select(MediaFile)).scalars().all()\n",
        "    return db.query(MediaFile).all()\n",
        "    stmt = select(MediaFile).join(Other)\n    return db.scalars(stmt).all()\n",
    ],
)
def test_reading_every_row_without_a_filter_or_limit_is_a_finding(body: str) -> None:
    assert _count(body) == {"unbounded_read": 1}


@pytest.mark.unit
@pytest.mark.parametrize(
    "body",
    [
        "    return db.execute(select(MediaFile).where(MediaFile.id == n)).scalars().all()\n",
        "    return db.query(MediaFile).filter_by(id=n).all()\n",
        "    return db.execute(select(MediaFile).order_by(MediaFile.id).limit(n)).scalars().all()\n",
        "    return db.execute(select(MediaFile).yield_per(n)).scalars().all()\n",
        "    return db.execute(select(func.count(MediaFile.id))).all()\n",
        "    return [r for r in db.execute(select(MediaFile))]\n",
    ],
)
def test_a_filtered_bounded_or_aggregate_read_is_clean(body: str) -> None:
    got = _count(body)
    assert "unbounded_read" not in got


@pytest.mark.unit
def test_scripts_are_out_of_scope() -> None:
    body = "    return db.query(MediaFile).all()\n"
    assert _count(body, "backend/app/scripts/tool.py") == {}


@pytest.mark.unit
@pytest.mark.parametrize(
    "body",
    [
        "    for row in n:\n        db.execute(select(MediaFile).where(MediaFile.id == row))\n",
        "    return [db.scalar(select(MediaFile.id).where(MediaFile.id == r)) for r in n]\n",
        "    return {r: db.get(MediaFile, r) for r in n}\n",
        "    for row in n:\n        db.refresh(row)\n",
        "    for row in n:\n        find_it(db, row)\n",
    ],
)
def test_a_query_per_row_is_a_finding(body: str) -> None:
    head = HEAD + ""
    src = "from app.services.file_queries import find_it\n" + head
    counts: dict[str, int] = guard.count_rules(src + body, "backend/app/services/x.py")
    assert counts.get("query_in_loop") == 1


@pytest.mark.unit
@pytest.mark.parametrize(
    "body",
    [
        "    rows = db.execute(select(MediaFile).where(MediaFile.id.in_(n))).scalars().all()\n"
        "    return [r.id for r in rows]\n",
        "    for row in db.execute(select(MediaFile).where(MediaFile.id.in_(n))):\n        pass\n",
        "    return [x for x in n if x]\n",
        "    for row in n:\n        other.get(row, 1)\n",
    ],
)
def test_one_query_then_a_loop_over_the_rows_is_clean(body: str) -> None:
    counts = _count(body, "backend/app/services/x.py")
    assert "query_in_loop" not in counts


@pytest.mark.unit
def test_tasks_db_and_startup_are_not_read_for_the_loop_rule() -> None:
    body = "    for row in n:\n        db.execute(select(MediaFile).where(MediaFile.id == row))\n"
    for rel in (
        "backend/app/tasks/t.py",
        "backend/app/db/migrations.py",
        "backend/app/startup/s.py",
    ):
        assert "query_in_loop" not in _count(body, rel)


@pytest.mark.unit
def test_clean_tree_passes_with_an_empty_baseline(tmp_path: Path) -> None:
    root = make_tree(tmp_path, {"backend/app/services/ok.py": "x = 1\n"})
    assert run_guard(guard, root, tmp_path / "b.txt") == 0


BAD = HEAD + "    return db.execute(select(MediaFile).limit(n)).scalars().all()\n"


@pytest.mark.unit
def test_a_new_site_fails_and_the_key_is_path_and_rule(tmp_path: Path) -> None:
    root = make_tree(tmp_path, {"backend/app/services/x.py": BAD})
    assert guard.scan(root) == {"backend/app/services/x.py (unordered_page)": 1}
    assert run_guard(guard, root, tmp_path / "b.txt") == 1


@pytest.mark.unit
def test_shrink_fails_until_tightened_and_a_stale_entry_is_removed(tmp_path: Path) -> None:
    root = make_tree(tmp_path, {"backend/app/services/x.py": BAD})
    baseline = tmp_path / "b.txt"
    record_baseline(
        guard, root, baseline, "pre-existing unordered page, planted by the test as accepted debt"
    )
    (root / "backend/app/services/x.py").write_text("x = 1\n", encoding="utf-8")
    assert run_guard(guard, root, baseline) == 1
    assert run_guard(guard, root, baseline, "--tighten") == 0
    assert baseline.read_text(encoding="utf-8") == ""


@pytest.mark.unit
def test_unparseable_file_fails_closed(tmp_path: Path) -> None:
    root = make_tree(tmp_path, {"backend/app/services/broken.py": "def (:\n"})
    assert run_guard(guard, root, tmp_path / "b.txt") == 2


@pytest.mark.unit
def test_prefilter_never_hides_a_site_of_the_real_tree() -> None:
    paths = sorted((REPO / "backend" / "app").rglob("*.py"))
    hidden = []
    for path in paths:
        source = path.read_text(encoding="utf-8")
        rel = path.relative_to(REPO).as_posix()
        if not guard.may_hold_site(source) and guard.count_rules(source, rel):
            hidden.append(rel)
    assert len(paths) > 100
    assert hidden == []


@pytest.mark.unit
def test_real_repo_matches_committed_baseline() -> None:
    start = time.process_time()
    assert guard.main(["--root", str(REPO)]) == 0
    assert time.process_time() - start < 20


@pytest.mark.unit
def test_empty_reports_the_baselined_finding_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_tree(tmp_path, {"backend/app/services/x.py": BAD})
    baseline = tmp_path / "b.txt"
    record_baseline(
        guard, root, baseline, "pre-existing unordered page, planted by the test as accepted debt"
    )
    before = baseline.read_text(encoding="utf-8")
    assert run_guard(guard, root, baseline) == 0
    capsys.readouterr()
    assert run_guard(guard, root, baseline, "--empty") == 1
    captured = capsys.readouterr()
    assert "new violation" in captured.out + captured.err
    assert baseline.read_text(encoding="utf-8") == before
