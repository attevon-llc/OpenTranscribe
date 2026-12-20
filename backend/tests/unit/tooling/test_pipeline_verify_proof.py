"""Leg ``verify`` reads this run's status rows instead of repeating legs 1.6, 1.9 and 1.1b (D-016).

``release.sh verify`` (``scripts/release/30-verify.sh``) used to run the deployment matrix, the
dependency audit and the docs build again after legs 1.6, 1.9 and the push-stage ``docs-build``
hook had run them on the same commit. The pipeline now passes each proof as a ``proof_env``
variable naming its ``status.tsv``; verify re-checks the row (clean tree, HEAD, PASS) and records
the criterion as passed, or runs the check itself when the row is absent, stale or not a PASS.

Each block runs here out of the real ``30-verify.sh``, with ``record`` stubbed and the check
itself unable to pass (no validator, no docs ``node_modules``, an audit that finds an advisory),
so a recorded pass can only come from the proof.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.unit.tooling._pipeline_pkg import PIPELINE
from tests.unit.tooling._pipeline_pkg import ROOT
from tests.unit.tooling._pipeline_pkg import load

model = load("model")
VERIFY_SH = ROOT / "scripts" / "release" / "30-verify.sh"
HELPER = ("# leg_proven <status.tsv> <leg>:", "# Every documented deployment permutation")
BLOCKS = {
    "deployment-matrix": (
        "# Every documented deployment permutation",
        "# Release-artifact manifest",
        "OT_DEPLOYMENTS_PROVEN_BY",
        "1.6",
    ),
    "docs-build": (
        "# Docs build",
        "# Visual baselines vs the UI",
        "OT_DOCS_PROVEN_BY",
        "1.1b",
    ),
    "dependency-audit-clean": (
        "# Known critical/high advisories in the tree being released.",
        "# ── The criteria file and this script must agree",
        "OT_AUDIT_PROVEN_BY",
        "1.9",
    ),
}


def _between(source: str, begin: str, end: str) -> str:
    assert begin in source and end in source, f"{begin!r} or {end!r} moved"
    return source[source.index(begin) : source.index(end)]


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "c")
    return root


def _run(repo: Path, criterion: str, env_line: str) -> str:
    source = VERIFY_SH.read_text(encoding="utf-8")
    begin, end, _, _ = BLOCKS[criterion]
    audit = repo.parent / "fake-audit"
    audit.write_text("#!/bin/bash\necho 'BLOCKING  npm x GHSA-test [high]'\nexit 1\n")
    audit.chmod(0o755)
    script = (
        "set -euo pipefail\n"
        f'CRITERIA_PY="{audit}"\n'
        f"{env_line}\n"
        'record() { echo "RECORD $1 $2 | ${3:-}"; }\n'
        f"{_between(source, *HELPER)}\n"
        f"{_between(source, begin, end)}\n"
    )
    proc = subprocess.run(
        ["bash", "-c", script], cwd=repo, capture_output=True, text=True, timeout=60
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def _status(tmp_path: Path, leg: str, verdict: str, commit: str) -> Path:
    status = tmp_path / "status.tsv"
    status.write_text(f"{leg}\t{verdict}\t{commit}\t12\n", encoding="utf-8")
    return status


@pytest.mark.parametrize("criterion", sorted(BLOCKS))
def test_a_pass_row_of_this_commit_is_recorded_without_rerunning(
    tmp_path: Path, repo: Path, criterion: str
) -> None:
    _, _, var, leg = BLOCKS[criterion]
    status = _status(tmp_path, leg, "PASS", _git(repo, "rev-parse", "HEAD"))
    out = _run(repo, criterion, f'export {var}="{status}"')
    assert out.startswith(f"RECORD {criterion} pass"), out
    assert f"leg {leg}" in out


@pytest.mark.parametrize("criterion", sorted(BLOCKS))
def test_without_a_proof_the_check_runs_and_cannot_pass_here(repo: Path, criterion: str) -> None:
    """CONTROL: the same block with no proof runs its own check, which fails in this scratch repo."""
    out = _run(repo, criterion, "")
    assert not out.startswith(f"RECORD {criterion} pass"), out


@pytest.mark.parametrize("criterion", sorted(BLOCKS))
def test_a_stale_failed_or_dirty_proof_runs_the_check(
    tmp_path: Path, repo: Path, criterion: str
) -> None:
    _, _, var, leg = BLOCKS[criterion]
    head = _git(repo, "rev-parse", "HEAD")
    for verdict, commit in (("PASS", "0" * 40), ("FAIL", head), ("PASS", f"{head}-dirty")):
        status = _status(tmp_path, leg, verdict, commit)
        assert not _run(repo, criterion, f'export {var}="{status}"').startswith(
            f"RECORD {criterion} pass"
        ), (verdict, commit)
    status = _status(tmp_path, leg, "PASS", head)
    (repo / "stray.txt").write_text("x\n", encoding="utf-8")
    assert not _run(repo, criterion, f'export {var}="{status}"').startswith(
        f"RECORD {criterion} pass"
    ), "a dirty tree is not the commit the row proved"


def test_the_verify_leg_waits_for_and_reads_the_legs_it_no_longer_repeats() -> None:
    leg = model.load(PIPELINE / "legs.toml").legs["verify"]
    wanted = {spec[2]: spec[3] for spec in BLOCKS.values()}
    assert leg.proof_env == wanted
    assert set(wanted.values()) <= set(leg.after)
