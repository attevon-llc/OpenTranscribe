"""Leg 1.2 measures the backend suite itself, and a summary that cannot vouch says NOT MEASURED.

G0 on fba731b2f recorded leg 1.2 as FAIL (exit 1) while its own output said "NOT MEASURED: the
saved run is from commit eb7246c8e..., the tree is at fba731b2f...". Two defects:

* ``run-backend-tests.sh --summary`` returned 1, the product-failure code, for "there is no
  evidence for this tree". Under the standard contract that is 5 (NOT MEASURED), which the matrix
  records as SKIP, never FAIL and never PASS.
* The leg depended on a run nobody had made. Stage 1 needs no stack, so the leg now runs the suite
  on a throwaway Postgres migrated with this tree's alembic (``--throwaway-db``), the same way leg
  1.10 does; it no longer re-reports somebody else's artifact.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
MATRIX = REPO / "scripts" / "test" / "test-matrix.sh"
RUNNER = REPO / "scripts" / "test" / "run-backend-tests.sh"
_JUNIT = (
    '<?xml version="1.0" encoding="utf-8"?>\n<testsuites><testsuite name="pytest" errors="0" '
    'failures="0" skipped="0" tests="3" time="1.5"/></testsuites>\n'
)


def _runner(base: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, OT_TEST_OUT_DIR=str(base))
    return subprocess.run(
        [str(RUNNER), *args], capture_output=True, text=True, env=env, check=False, timeout=120
    )


def _seed(base: Path, sha: str, epoch: int) -> None:
    out = Path(_runner(base, "--log").stdout.strip()).parent
    out.mkdir(parents=True, exist_ok=True)
    (out / "last.xml").write_text(_JUNIT)
    (out / "last.meta").write_text(f"sha={sha}\nepoch={epoch}\n")


def _head() -> str:
    return subprocess.run(
        ["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.mark.parametrize(
    "case", ["other-commit", "too-old", "no-run"], ids=["other-commit", "too-old", "no-run"]
)
def test_a_summary_with_no_evidence_for_this_tree_is_not_measured(
    tmp_path: Path, case: str
) -> None:
    if case == "other-commit":
        _seed(tmp_path, "0" * 40, int(time.time()))
    elif case == "too-old":
        _seed(tmp_path, _head(), int(time.time()) - 10 * 86400)
    done = _runner(tmp_path, "--require-fresh", "--summary")
    assert done.returncode == 5, done.stderr
    assert "NOT MEASURED" in done.stderr


def test_a_fresh_summary_still_passes(tmp_path: Path) -> None:
    """CONTROL: evidence for this commit, made just now, is reported as before."""
    _seed(tmp_path, _head(), int(time.time()))
    done = _runner(tmp_path, "--require-fresh", "--summary")
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("PASS")


def test_leg_1_2_runs_the_suite_itself_without_a_stack() -> None:
    block = re.search(r"^LEGS=\(\n(.*?)^\)", MATRIX.read_text(), re.DOTALL | re.MULTILINE)
    assert block
    leg = re.search(r'^\s*"1\.2\|1\|[^|]*\|([^|]*)\|standard"', block.group(1), re.MULTILINE)
    assert leg, "leg 1.2 is missing"
    # Its own output dir: legs 1.2 and 1.10 must not publish last.* into one checkout directory.
    assert leg.group(1) == (
        'OT_TEST_OUT_DIR=\\"\\${OT_TEST_OUT_DIR:-\\$PWD/.test-matrix/out}/1.2\\" '
        "scripts/test/run-backend-tests.sh --throwaway-db"
    ), leg.group(1)
