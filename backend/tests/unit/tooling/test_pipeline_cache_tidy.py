"""``release-tidy.sh`` keeps the result store bounded: records older than 30 days whose run is gone.

Runs the real script in a throwaway repo through ``test_release_tidy``'s harness (fake
``opentr.sh``, docker, cargo and cleanup tool), with the real ``scripts/pipeline/cache.py`` and a
store in a temporary directory. Dry-run lists; ``--yes`` removes; a record whose run directory
still exists, or that is recent, stays.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
from pathlib import Path

import pytest

from tests.unit.tooling.test_release_tidy import REPO_ROOT
from tests.unit.tooling.test_release_tidy import TIDY_SH
from tests.unit.tooling.test_release_tidy import _git
from tests.unit.tooling.test_release_tidy import _run

pytestmark = pytest.mark.unit


@pytest.fixture
def tidy_repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    (r / "scripts" / "release").mkdir(parents=True)
    (r / "scripts" / "release-tests" / "lib").mkdir(parents=True)
    (r / "scripts" / "pipeline").mkdir(parents=True)
    shutil.copy(TIDY_SH, r / "scripts" / "release" / "release-tidy.sh")
    shutil.copy(
        REPO_ROOT / "scripts" / "release-tests" / "lib" / "main-checkout.sh",
        r / "scripts" / "release-tests" / "lib" / "main-checkout.sh",
    )
    shutil.copy(REPO_ROOT / "scripts" / "pipeline" / "cache.py", r / "scripts" / "pipeline")
    _git(r, "init", "-q", "-b", "master")
    _git(r, "config", "user.email", "t@example.invalid")
    _git(r, "config", "user.name", "t")
    _git(r, "add", "-A")
    _git(r, "commit", "-q", "-m", "init")
    return r


def _record(store: Path, key: str, *, age_days: int, run_dir: Path) -> Path:
    path = store / key[:2] / f"{key}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    when = dt.datetime.now(dt.UTC) - dt.timedelta(days=age_days)
    rec = {
        "key": key,
        "verdict": "PASS",
        "schema": "v1",
        "utc": when.isoformat(),
        "run_dir": str(run_dir),
    }
    path.write_text(json.dumps(rec))
    return path


def test_old_records_of_gone_runs_are_listed_then_removed(tidy_repo: Path, tmp_path: Path) -> None:
    store = tmp_path / "store"
    live_run = tmp_path / "run-kept"
    live_run.mkdir()
    stale = _record(store, "a" * 64, age_days=40, run_dir=tmp_path / "run-gone")
    kept_live = _record(store, "b" * 64, age_days=40, run_dir=live_run)
    kept_new = _record(store, "c" * 64, age_days=3, run_dir=tmp_path / "run-gone")
    env = {"OT_RESULT_CACHE_DIR": str(store)}

    proc, _ = _run(tidy_repo, tmp_path, extra_env=env)
    assert proc.returncode == 0, proc.stderr
    assert "== result-cache" in proc.stdout
    assert f"would remove result record: {stale}" in proc.stdout
    assert stale.exists(), "a dry run removes nothing"

    proc, _ = _run(tidy_repo, tmp_path, "--yes", extra_env=env)
    assert proc.returncode == 0, proc.stderr
    assert f"removed result record: {stale}" in proc.stdout
    assert [stale.exists(), kept_live.exists(), kept_new.exists()] == [False, True, True]


def test_a_failing_expiry_fails_the_tidy(tidy_repo: Path, tmp_path: Path) -> None:
    """The store step reports its own failure instead of vanishing into a green run."""
    (tidy_repo / "scripts" / "pipeline" / "cache.py").write_text("import sys\nsys.exit(2)\n")
    proc, _ = _run(tidy_repo, tmp_path, extra_env={"OT_RESULT_CACHE_DIR": str(tmp_path / "s")})
    assert proc.returncode == 1, proc.stdout + proc.stderr
