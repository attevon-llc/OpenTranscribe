"""``test-matrix.sh --reuse``: a leg that passed on the same content key is REUSED, never re-run.

Drives the real dispatcher in a committed scratch repository (``_matrix_scratch``) with leg 1.8's
command replaced by one that counts its runs in a file outside the tree, and the result store in
a temporary directory. The plan's proofs 2 and 3 (fast-pipeline plan 4.3) are checked at this
level too: a non-PASS and a dirty tree never produce a record, so they can never come back as a
REUSED pass.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.unit.tooling._matrix_scratch import REPO
from tests.unit.tooling._matrix_scratch import git
from tests.unit.tooling._matrix_scratch import scratch_repo

pytestmark = pytest.mark.unit

_LEG_CMD = "backend/venv/bin/python3 scripts/guards/audit-route-coverage.py --json"
TEST_STAGE = REPO / "scripts" / "release" / "60-test.sh"


class Matrix:
    """A scratch repository whose leg 1.8 appends to ``runs`` and exits ``code``."""

    def __init__(self, tmp_path: Path, code: int = 0) -> None:
        self.runs = tmp_path / "runs.log"
        self.store = tmp_path / "store"
        self.root = scratch_repo(tmp_path, {_LEG_CMD: f"echo run >> {self.runs}; exit {code}"})
        pipeline = self.root / "scripts" / "pipeline"
        pipeline.mkdir(parents=True)
        shutil.copy(REPO / "scripts" / "pipeline" / "cache.py", pipeline)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "pipeline")

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", "scripts/test/test-matrix.sh", *args],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=120,
            env={**os.environ, "OT_RESULT_CACHE_DIR": str(self.store)},
        )

    def count(self) -> int:
        return len(self.runs.read_text().splitlines()) if self.runs.exists() else 0

    def records(self) -> list[Path]:
        return sorted(self.store.rglob("*.json")) if self.store.exists() else []

    def newest_status(self) -> list[str]:
        newest = sorted((self.root / ".test-matrix").glob("*/status.tsv"))[-1]
        return newest.read_text().rstrip("\n").split("\t")


def test_a_second_run_on_the_same_tree_reuses_the_pass(tmp_path: Path) -> None:
    m = Matrix(tmp_path)
    first = m.run("--only", "1.8", "--reuse")
    assert first.returncode == 0, first.stderr
    assert m.count() == 1 and len(m.records()) == 1
    row = m.newest_status()
    assert row[:2] == ["1.8", "PASS"] and len(row) == 4, row
    first_dir = str(sorted((m.root / ".test-matrix").glob("2*"))[0])

    second = m.run("--only", "1.8", "--reuse")
    assert second.returncode == 0, second.stderr
    assert m.count() == 1, "a REUSED leg must not run again"
    row = m.newest_status()
    assert row[:3] == ["1.8", "PASS", git(m.root, "rev-parse", "HEAD")], row
    assert row[4] == f"reused_from={first_dir}", row
    report = sorted((m.root / ".test-matrix").glob("*/REPORT.md"))[-1].read_text()
    assert f"REUSED from {first_dir}" in report
    assert "REUSED" in second.stderr


def test_without_the_flag_nothing_is_read_or_written(tmp_path: Path) -> None:
    m = Matrix(tmp_path)
    for _ in range(2):
        assert m.run("--only", "1.8").returncode == 0
    assert m.count() == 2 and m.records() == []


def test_a_content_change_misses_and_runs(tmp_path: Path) -> None:
    m = Matrix(tmp_path)
    assert m.run("--only", "1.8", "--reuse").returncode == 0
    (m.root / "new.txt").write_text("content\n")
    git(m.root, "add", "new.txt")
    git(m.root, "commit", "-q", "-m", "content")
    assert m.run("--only", "1.8", "--reuse").returncode == 0
    assert m.count() == 2 and len(m.newest_status()) == 4


@pytest.mark.parametrize(
    ("code", "verdict", "rc"), [(5, "SKIP", 5), (1, "FAIL", 1), (70, "FAIL", 1), (3, "BLOCKED", 3)]
)
def test_a_non_pass_is_never_recorded_or_reused(
    tmp_path: Path, code: int, verdict: str, rc: int
) -> None:
    """Proof 2: a SKIP/NOT MEASURED (and every other red) leg runs again every time."""
    m = Matrix(tmp_path, code=code)
    for _ in range(2):
        done = m.run("--only", "1.8", "--reuse")
        assert done.returncode == rc, done.stderr
        assert m.newest_status()[:2] == ["1.8", verdict]
    assert m.count() == 2 and m.records() == []


def test_a_dirty_tree_is_never_keyed_recorded_or_reused(tmp_path: Path) -> None:
    """Proof 3: the PASS of a dirty tree proves no commit, so it is not recorded."""
    m = Matrix(tmp_path)
    (m.root / "stray.txt").write_text("uncommitted\n")
    for _ in range(2):
        done = m.run("--only", "1.8", "--reuse")
        assert done.returncode == 0, done.stderr
        assert "dirty tree is never keyed" in done.stderr
    assert m.count() == 2 and m.records() == []
    assert m.newest_status()[2].endswith("-dirty")


def test_a_leg_that_reads_outside_the_tree_always_runs(tmp_path: Path) -> None:
    root = scratch_repo(tmp_path, {"python3 scripts/security/dependency-audit.py": "true"})
    done = subprocess.run(
        ["bash", "scripts/test/test-matrix.sh", "--only", "1.9", "--reuse"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "OT_RESULT_CACHE_DIR": str(tmp_path / "store")},
    )
    assert done.returncode == 0, done.stderr
    assert "reads state outside the tree; it always runs" in done.stderr
    assert not (tmp_path / "store").exists()


def test_every_reusable_leg_is_a_stage_1_leg_other_than_the_advisory_audit() -> None:
    text = (REPO / "scripts" / "test" / "test-matrix.sh").read_text()
    block = text[text.index("REUSABLE_LEGS=(") : text.index(")", text.index("REUSABLE_LEGS=("))]
    ids = [line.strip().strip('"').split("|")[0] for line in block.splitlines()[1:] if "|" in line]
    assert ids and all(i.startswith("1.") for i in ids), ids
    assert "1.9" not in ids, "the advisory audit asks databases that change daily"
    assert "1.6" not in ids, "the deployment validation reads the untracked .env (D-017)"


# ── readers of status.tsv keep working on a reused (5-column) row ───────────────────────────


def _status_5col(root: Path, commit: str) -> Path:
    run = root / ".test-matrix" / "20261219T000000Z"
    run.mkdir(parents=True)
    path = run / "status.tsv"
    path.write_text(f"1.1b\tPASS\t{commit}\t0\treused_from=/runs/earlier\n")
    return path


def test_frontend_proof_file_accepts_a_reused_1_1b_pass(tmp_path: Path) -> None:
    m = Matrix(tmp_path)
    proof = _status_5col(m.root, git(m.root, "rev-parse", "HEAD"))
    done = m.run("--dry-run", "--only", "2a")
    assert done.returncode == 0, done.stderr
    assert f"OT_FRONTEND_PROVEN_BY={proof} " in done.stderr


def test_60_test_frontend_proven_by_accepts_a_reused_1_1b_pass(tmp_path: Path) -> None:
    m = Matrix(tmp_path)
    proof = _status_5col(m.root, git(m.root, "rev-parse", "HEAD"))
    body = subprocess.run(
        ["sed", "-n", "/^frontend_proven_by()/,/^}/p", str(TEST_STAGE)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert body.strip()
    done = subprocess.run(
        ["bash", "-c", f'{body}\nfrontend_proven_by "$1"', "_", str(proof)],
        cwd=m.root,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
