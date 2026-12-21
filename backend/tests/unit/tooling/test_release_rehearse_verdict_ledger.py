"""The pipeline's rehearsal verdict is recorded in release.sh's ledger, and a round starts clean.

Pre-review 2026-12-21 F4: the round's rh-* legs and rh-verdict called 65-rehearse.sh directly, so
nothing wrote `.release/<v>/steps/rehearse`; a failed row from 2026-12-02 stayed there and 70-tag
refused. `release.sh rehearse <v> --verdict-only` now runs the verdict through run_stage, which
writes the row at HEAD, and `release.sh reset <v> --only rehearse` clears that one row at the start
of a round, so an older row can never stand in for this round's verdict.

Drives the REAL release.sh in a scratch git repo beside a stub 65-rehearse.sh that logs its
arguments and exits with STUB_RC.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPTS = REPO_ROOT / "scripts"

STUB = '#!/bin/bash\necho "$*" >> "$STUB_LOG"\nexit "${STUB_RC:-0}"\n'
#: Stands in for cache.py's `key` so a stage has a content key (stage_reuse_key).
FAKE_PY = "#!/bin/bash\nprintf 'K1\\tstub\\n'\n"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    for rel in (
        "release/release.sh",
        "release/patch-lib.sh",
        "release/live-stack-lib.sh",
        "release-tests/lib/versions.sh",
        "lib/log.sh",
        "lib/fresh-stack-claim.sh",
    ):
        (root / "scripts" / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(SCRIPTS / rel, root / "scripts" / rel)
    stub = root / "scripts" / "release" / "65-rehearse.sh"
    stub.write_text(STUB)
    stub.chmod(0o755)
    (root / "scripts" / "release" / "release.sh").chmod(0o755)
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "c1")
    return root


def _release(tree: Path, *args: str, **env: str) -> tuple[subprocess.CompletedProcess[str], str]:
    log = tree.parent / "stub.log"
    log.write_text("")
    proc = subprocess.run(
        [str(tree / "scripts" / "release" / "release.sh"), *args],
        cwd=tree,
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(tree.parent),
            "USER": "tester",
            "STUB_LOG": str(log),
            **env,
        },
    )
    return proc, log.read_text()


def _row(tree: Path, stage: str) -> dict[str, str]:
    path = tree / ".release" / "v1.2.3" / "steps" / stage
    return dict(line.split("=", 1) for line in path.read_text().splitlines())


def test_the_verdict_runs_through_run_stage_and_writes_the_row_at_head(tree: Path) -> None:
    proc, calls = _release(tree, "rehearse", "1.2.3", "--verdict-only")
    assert proc.returncode == 0, proc.stderr
    assert calls.split() == ["--verdict-only", "v1.2.3"], calls
    row = _row(tree, "rehearse")
    assert row["status"] == "done"
    assert row["sha"] == _git(tree, "rev-parse", "--short", "HEAD")


def test_a_failed_verdict_is_recorded_failed(tree: Path) -> None:
    proc, _ = _release(tree, "rehearse", "1.2.3", "--verdict-only", STUB_RC="1")
    assert proc.returncode == 1, proc.stderr
    assert _row(tree, "rehearse")["status"] == "failed"


def test_verdict_only_never_reuses_an_earlier_pass(tree: Path) -> None:
    """The verdict reads THIS run's scenario records: an earlier pass on the same key is no answer."""
    legs = tree / ".release" / "v1.2.3" / "legs.tsv"
    legs.parent.mkdir(parents=True)
    legs.write_text("x\n")
    py = tree.parent / "fakepy"
    py.write_text(FAKE_PY)
    py.chmod(0o755)
    steps = legs.parent / "steps"
    steps.mkdir()
    (steps / "rehearse").write_text("status=done\nwhen=2026-01-01T00:00:00Z\nkey=K1\n")
    _, calls = _release(tree, "rehearse", "1.2.3", OT_PIPELINE_PYTHON=str(py))
    assert calls == "", "CONTROL: a full rehearse on the same key is reused and runs nothing"
    proc, calls = _release(
        tree, "rehearse", "1.2.3", "--verdict-only", OT_PIPELINE_PYTHON=str(py), STUB_RC="1"
    )
    assert calls.split() == ["--verdict-only", "v1.2.3"], "the verdict must run"
    assert proc.returncode == 1
    assert _row(tree, "rehearse")["status"] == "failed"


def test_verdict_only_belongs_to_the_rehearse_stage(tree: Path) -> None:
    proc, calls = _release(tree, "test", "1.2.3", "--verdict-only")
    assert proc.returncode == 2, proc.stderr
    assert calls == ""


def test_reset_only_rehearse_clears_that_row_and_keeps_the_rest(tree: Path) -> None:
    steps = tree / ".release" / "v1.2.3" / "steps"
    steps.mkdir(parents=True)
    (steps / "rehearse").write_text("status=failed\nsha=bb0514d06\n")
    (steps / "test").write_text("status=done\nsha=abc\n")
    proc, _ = _release(tree, "reset", "1.2.3", "--only", "rehearse", "--yes")
    assert proc.returncode == 0, proc.stderr
    assert not (steps / "rehearse").exists()
    assert (steps / "test").read_text() == "status=done\nsha=abc\n", (
        "a reused test or scan row is the evidence tag reads: only the named stage is cleared"
    )


def test_reset_only_refuses_an_unknown_stage(tree: Path) -> None:
    steps = tree / ".release" / "v1.2.3" / "steps"
    steps.mkdir(parents=True)
    (steps / "rehearse").write_text("status=failed\n")
    proc, _ = _release(tree, "reset", "1.2.3", "--only", "rehearsal", "--yes")
    assert proc.returncode == 2, proc.stderr
    assert (steps / "rehearse").exists()
