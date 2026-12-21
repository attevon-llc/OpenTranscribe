"""Tests for ``scripts/guards/check_status_writes.py`` (a row status moves through a named transition)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.support._guard_harness import REPO
from tests.unit.support._guard_harness import load_guard
from tests.unit.support._guard_harness import make_tree
from tests.unit.support._guard_harness import record_baseline
from tests.unit.support._guard_harness import run_guard

guard = load_guard("check_status_writes")

WRITE = "def f(task):\n    task.status = 'failed'\n"
TWO = WRITE + "\n\ndef g(file):\n    file.status = 'error'\n"
REASON = "pre-existing direct row-status write, planted by the test"


def _count(source: str) -> int:
    count: int = guard.count_writes(source, "backend/app/services/x.py")
    return count


@pytest.mark.unit
@pytest.mark.parametrize(
    "source",
    [
        WRITE,
        "def f(t):\n    t.status: str = 'x'\n",
        "def f(a, b):\n    a.status, b.status = 1, 2\n",
        "def f(a):\n    a.status = a.other.status = 3\n",
        "def f(rows):\n    for r.status in rows:\n        pass\n",
        "def f(t):\n    setattr(t, 'status', 'x')\n",
        "def f(m):\n    m.file.status = 'x'\n",
    ],
)
def test_a_direct_row_status_write_is_counted(source: str) -> None:
    assert _count(source) >= 1


@pytest.mark.unit
@pytest.mark.parametrize(
    "source",
    [
        "class E:\n    def __init__(self, status):\n        self.status = status\n",
        "class E:\n    @classmethod\n    def f(cls):\n        cls.status = 1\n",
        "def f(t):\n    return t.status == 'x'\n",
        "def f(t):\n    t.progress = 1\n",
        "def f(t):\n    x = t.status\n    return x\n",
        "def f(d):\n    d['status'] = 'x'\n",
        "Q = 'UPDATE t SET status = 1'\n",
        "def f(t):\n    setattr(t, 'progress', 1)\n",
    ],
)
def test_reads_self_fields_sql_text_and_other_columns_are_not_counted(source: str) -> None:
    assert _count(source) == 0


@pytest.mark.unit
@pytest.mark.parametrize(
    "source",
    [
        "def f(db):\n    db.execute(update(Task).where(Task.id == 1).values(status='failed'))\n",
        "def f(db):\n    db.execute(update(MediaFile).values(status='error', progress=1))\n",
        "def f(db, v):\n    db.execute(update(Task).where(Task.id == 1).values(**v))\n",
        "def f(db, v):\n    db.execute(update(Task).values(v))\n",
        "def f(db):\n    db.execute(update(Task).values({Task.status: 'failed'}))\n",
        "def f(db):\n    db.query(Task).filter(Task.id == 1).update({Task.status: 'x'})\n",
        "def f(db):\n    db.query(MediaFile).filter(MediaFile.id == 1).update({'status': 'x'})\n",
    ],
)
def test_a_core_status_update_of_a_job_table_is_counted(source: str) -> None:
    """D-007 review: a Core or bulk UPDATE can move a job row's status past the transitions."""
    assert _count(source) == 1


@pytest.mark.unit
@pytest.mark.parametrize(
    "source",
    [
        "def f(db):\n    db.execute(update(MediaFile).values(playback_path=None))\n",
        "def f(db, v):\n    db.execute(update(MediaFile).values(**v))\n",
        "def f(db):\n    db.query(MediaFile).update({MediaFile.summary_status: None})\n",
        "def f(db, v):\n    db.execute(update(ChatMessage).values(status='x'))\n",
        "def f(db):\n    db.query(ChatMessage).update({ChatMessage.status: 'x'})\n",
        "def f(db):\n    db.execute(update(Task).values(progress=1.0))\n",
        "def f(db):\n    db.execute(select(Task).where(Task.status == 'x'))\n",
    ],
)
def test_other_tables_and_other_job_columns_are_not_counted(source: str) -> None:
    assert _count(source) == 0


@pytest.mark.unit
def test_two_writes_in_one_file_count_twice() -> None:
    assert _count(TWO) == 2


@pytest.mark.unit
def test_clean_tree_passes_with_an_empty_baseline(tmp_path: Path) -> None:
    root = make_tree(tmp_path, {"backend/app/services/ok.py": "x = 1\n"})
    assert run_guard(guard, root, tmp_path / "b.txt") == 0


@pytest.mark.unit
def test_a_planted_new_write_fails_and_the_key_is_the_path(tmp_path: Path) -> None:
    root = make_tree(tmp_path, {"backend/app/services/x.py": WRITE})
    assert guard.scan(root) == {"backend/app/services/x.py": 1}
    assert run_guard(guard, root, tmp_path / "b.txt") == 1


@pytest.mark.unit
def test_a_new_write_in_a_clean_file_fails_against_a_baseline_of_others(tmp_path: Path) -> None:
    root = make_tree(
        tmp_path, {"backend/app/services/old.py": WRITE, "backend/app/services/new.py": "x = 1\n"}
    )
    baseline = tmp_path / "b.txt"
    record_baseline(guard, root, baseline, REASON)
    assert run_guard(guard, root, baseline) == 0
    (root / "backend/app/services/new.py").write_text(WRITE, encoding="utf-8")
    assert run_guard(guard, root, baseline) == 1


@pytest.mark.unit
def test_shrink_fails_until_tightened_and_growth_fails(tmp_path: Path) -> None:
    root = make_tree(tmp_path, {"backend/app/services/x.py": TWO})
    baseline = tmp_path / "b.txt"
    record_baseline(guard, root, baseline, REASON)
    assert run_guard(guard, root, baseline) == 0

    (root / "backend/app/services/x.py").write_text(WRITE, encoding="utf-8")
    assert run_guard(guard, root, baseline) == 1  # loosened baseline
    assert run_guard(guard, root, baseline, "--tighten") == 0
    assert baseline.read_text(encoding="utf-8").split("\t")[1] == "1"

    (root / "backend/app/services/x.py").write_text(TWO, encoding="utf-8")
    assert run_guard(guard, root, baseline) == 1  # grew past the baseline


@pytest.mark.unit
def test_stale_entry_fails_and_tighten_removes_it(tmp_path: Path) -> None:
    root = make_tree(tmp_path, {"backend/app/services/x.py": WRITE})
    baseline = tmp_path / "b.txt"
    record_baseline(guard, root, baseline, REASON)
    (root / "backend/app/services/x.py").write_text("x = 1\n", encoding="utf-8")
    assert run_guard(guard, root, baseline) == 1
    assert run_guard(guard, root, baseline, "--tighten") == 0
    assert baseline.read_text(encoding="utf-8") == ""


@pytest.mark.unit
def test_unparseable_file_fails_closed(tmp_path: Path) -> None:
    root = make_tree(tmp_path, {"backend/app/services/broken.py": "status = (:\n"})
    assert run_guard(guard, root, tmp_path / "b.txt") == 2


#: The row-type state machines: the only modules that may assign a row's ``status``. Adding one
#: is a reviewed decision (a new row type with its own lifecycle), never a way around the guard.
STATE_MACHINES = [
    "backend/app/services/jobs/task_status.py",
    "backend/app/services/watch_sources/file_row_status.py",
    "backend/app/services/privacy/ledger.py",
    "backend/app/services/takedown/takedown_service.py",
    "backend/app/services/takedown/takedown_notice_service.py",
    "backend/app/services/takedown/takedown_notification_service.py",
    "backend/app/services/jobs/task_row_queries.py",
    "backend/app/services/jobs/task_row_supersede_queries.py",
]


@pytest.mark.unit
def test_only_the_row_state_machines_are_allowlisted() -> None:
    allowlist = (REPO / "scripts/guards/allowlists/status_writes.txt").read_text(encoding="utf-8")
    rows = [ln.split("\t") for ln in allowlist.splitlines() if ln and not ln.startswith("#")]
    assert [row[0] for row in rows] == STATE_MACHINES
    assert all("state machine" in row[2] for row in rows)


@pytest.mark.unit
def test_real_repo_matches_committed_baseline() -> None:
    assert guard.main(["--root", str(REPO)]) == 0
