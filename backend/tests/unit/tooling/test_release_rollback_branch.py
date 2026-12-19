"""Scenario B's rollback tail follows the documented behaviour for each kind of hop.

Owner decision 2026-12-10: `update --version` / `--rollback` stay images-only. Across a release
that adds an app image (v0.7.0 adds opentranscribe-engine, which v0.6.x never published) the
product refuses before stopping anything, and the way back is a fresh install plus both backups.
So for such a hop, phase 14b asserts the refusal against the RUNNING TO stack (B-1..B-8) and
phase 16's FROM-image checks are not applicable; a same-topology hop keeps the full rollback.
These tests run the real lib/update-commands.sh with the scenario's real assertions library.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from tests.unit.support._shell_extract import script_text

HERE = Path(__file__).resolve().parent
RT = HERE.parents[3] / "scripts" / "release-tests"
LIB = RT / "lib" / "update-commands.sh"
ASSERTIONS = RT / "lib" / "assertions.sh"
TEST_UPGRADE = RT / "test-upgrade.sh"
SOURCE_ROOT = HERE.parents[3]


def _git_root() -> Path:
    out = subprocess.run(
        ["git", "-C", str(HERE), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    )
    return Path(out.stdout.strip())


def _repos(repo_root: Path, from_tag: str) -> subprocess.CompletedProcess[str]:
    script = (
        f'REPO_ROOT="{repo_root}"; source "{LIB}"; rb_repos_the_to_adds {from_tag}; echo "RC=$?"'
    )
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60)


def _tagged_repo(tmp_path: Path, tag_compose: str, tree_compose: str) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "docker-compose.yml").write_text(tag_compose, encoding="utf-8")
    for args in (
        ["init", "-q"],
        ["add", "docker-compose.yml"],
        ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "x"],
        ["tag", "v1.0.0"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    (repo / "docker-compose.yml").write_text(tree_compose, encoding="utf-8")
    (repo / "deploy/compose/docker-compose.prod.yml").parent.mkdir(parents=True, exist_ok=True)
    (repo / "deploy/compose/docker-compose.prod.yml").write_text("services: {}\n", encoding="utf-8")
    return repo


@pytest.mark.unit
def test_v061_is_a_cross_topology_hop_for_this_release() -> None:
    root = _git_root()
    if (
        subprocess.run(
            ["git", "-C", str(root), "rev-parse", "-q", "--verify", "v0.6.1"],
            capture_output=True,
            check=False,
        ).returncode
        != 0
    ):
        pytest.skip("needs the repository's release tags")
    proc = _repos(root, "v0.6.1")

    assert "davidamacey/opentranscribe-engine" in proc.stdout.split(), proc.stdout + proc.stderr


@pytest.mark.unit
def test_same_images_is_same_topology(tmp_path: Path) -> None:
    compose = "services:\n  backend:\n    image: davidamacey/opentranscribe-backend:x\n"
    proc = _repos(_tagged_repo(tmp_path, compose, compose), "v1.0.0")

    assert proc.stdout.strip() == "RC=0", proc.stdout + proc.stderr


@pytest.mark.unit
def test_an_unreadable_from_is_an_error_not_everything_new(tmp_path: Path) -> None:
    compose = "services:\n  backend:\n    image: davidamacey/opentranscribe-backend:x\n"
    proc = _repos(_tagged_repo(tmp_path, compose, compose), "v9.9.9")

    assert proc.stdout.strip() == "RC=2", proc.stdout + proc.stderr


FAKE_DOCKER = """#!/bin/bash
case "$1" in
  ps) cat "$STACK_FILE" ;;
  exec) printf '1|a.mp3|completed\\n2|b.mp3|completed\\n' ;;
esac
exit 0
"""
FAKE_CURL = """#!/bin/bash
case "$*" in
  *"/version"*) echo '{"version": "v0.7.0"}' ;;
  *"%{http_code}"*) printf 200 ;;
esac
exit 0
"""
REFUSES = """#!/bin/bash
echo "❌ These images could not be pulled and are not available locally:"
echo "   davidamacey/opentranscribe-engine:v0.6.1"
exit 1
"""
PROCEEDS = """#!/bin/bash
sed -i 's/:v0.7.0/:v0.6.1/' "$STACK_FILE"
sed -i 's/^OT_IMAGE_TAG=.*/OT_IMAGE_TAG=v0.6.1/' .env
exit 0
"""


def _phase_14b(tmp_path: Path, manager: str) -> str:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in (("docker", FAKE_DOCKER), ("curl", FAKE_CURL)):
        (bindir / name).write_text(body, encoding="utf-8")
        (bindir / name).chmod(0o755)
    stage = tmp_path / "root" / "rollback"
    stage.mkdir(parents=True)
    (stage / "opentranscribe.sh").write_text(manager, encoding="utf-8")
    (stage / "opentranscribe.sh").chmod(0o755)
    (stage / ".env").write_text("OT_IMAGE_TAG=v0.7.0\n", encoding="utf-8")
    stack = tmp_path / "stack.txt"
    stack.write_text(
        "a1 opentranscribe-backend davidamacey/opentranscribe-backend:v0.7.0 running\n"
        "b2 opentranscribe-frontend davidamacey/opentranscribe-frontend:v0.7.0 running\n",
        encoding="utf-8",
    )
    report = tmp_path / "REPORT.md"
    script = f"""
set -uo pipefail
export PATH="{bindir}:$PATH" STACK_FILE="{stack}"
REPO_ROOT="{SOURCE_ROOT}"; FROM_VERSION=v0.6.1; LOCAL_IMAGE_TAG=v0.7.0
TEST_ROOT="{tmp_path / "root"}"; TEST_REPORT_FILE="{report}"
TEST_BACKEND_PORT=5174; TEST_FRONTEND_PORT=5173; TEST_ADMIN_EMAIL=a; TEST_ADMIN_PASSWORD=b
gr_log() {{ :; }}; gr_die() {{ echo "DIE $*"; exit 1; }}
ac_login() {{ :; }}; ac_list_files() {{ echo '{{"files": [1, 2]}}'; }}
GR_SCENARIO_PROJECT=opentranscribe
sc_container() {{ case "$1" in backend | frontend) echo "opentranscribe-$1" ;; *) echo "pg-of-$1" ;; esac; }}
source "{ASSERTIONS}"
source "{LIB}"
rb_repos_the_to_adds() {{ echo davidamacey/opentranscribe-engine; }}
rb_phase_14b_cross_topology_rollback
"""
    subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60, check=False)
    return report.read_text(encoding="utf-8")


@pytest.mark.unit
def test_a_refused_rollback_that_changed_nothing_passes_b1_to_b8(tmp_path: Path) -> None:
    report = _phase_14b(tmp_path, REFUSES)

    assert "Rollback branch: cross-topology" in report, report
    verdicts = re.findall(r"^\| (PASS|FAIL|SKIP|NA) \| (B-\d)", report, re.M)
    assert {b for _, b in verdicts} == {f"B-{n}" for n in range(1, 9)}, verdicts
    assert all(v == "PASS" for v, _ in verdicts), report


@pytest.mark.unit
def test_a_rollback_that_went_ahead_fails_b1_b2_and_b4(tmp_path: Path) -> None:
    """Must fire: a command that 'succeeds' and moves the stack is exactly what B guards."""
    report = _phase_14b(tmp_path, PROCEEDS)

    failed = set(re.findall(r"^\| FAIL \| (B-\d)", report, re.M))
    assert {"B-1", "B-2", "B-3", "B-4"} <= failed, report


@pytest.mark.unit
def test_the_tail_takes_the_branch_before_running_the_rollback() -> None:
    text = script_text(TEST_UPGRADE)
    order = [text.index(f"    phase {p} ") for p in ("14", "14b", "15", "16")]
    assert order == sorted(order), "14b runs between the damage and the restore"
    body = re.search(r"\nphase_16_rollback_and_assert\(\) \{.*?\n\}\n", text, re.S)
    assert body, "phase_16_rollback_and_assert is gone"
    branch = body.group(0).find("rb_cross_topology_tail_not_applicable && return 0")
    assert 0 <= branch < body.group(0).find("./opentranscribe.sh update --rollback")
