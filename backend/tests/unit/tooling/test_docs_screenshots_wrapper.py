"""scripts/dev/docs-screenshots.sh: the one wrapper that runs a docs capture end to end.

Everything it calls is a stub here (docker, curl, the launcher, capture-group.sh, capture-gif.sh and
the capture python), each logging its arguments, so nothing starts a stack or opens a browser.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
WRAPPER = REPO_ROOT / "scripts" / "dev" / "docs-screenshots.sh"
SKILL_SCRIPTS = REPO_ROOT / ".claude" / "skills" / "docs-screenshots" / "scripts"
SECRET = "s3cr3t-never-printed"

LOGGING_STUB = '#!/usr/bin/env bash\necho "{name} $*" >>"$STUB_LOG"\n'
DOCKER_STUB = """#!/usr/bin/env bash
echo "docker $*" >>"$STUB_LOG"
case "$1" in
  ps) [ -e "$STUB_STATE/up" ] && echo abc123 ;;
  port) echo "0.0.0.0:5999" ;;
esac
exit 0
"""
OPENTR_STUB = """#!/usr/bin/env bash
echo "opentr $*" >>"$STUB_LOG"
case "$1" in
  start) touch "$STUB_STATE/up" ;;
  fresh-destroy) rm -f "$STUB_STATE/up" ;;
esac
"""
CAPTURE_GROUP_STUB = """#!/usr/bin/env bash
echo "capture-group $*" >>"$STUB_LOG"
[ "$1" = "${STUB_FAIL_GROUP:-}" ] && exit 1
exit 0
"""


def _exe(path: Path, body: str) -> Path:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@pytest.fixture
def rig(tmp_path: Path) -> dict[str, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    scripts = tmp_path / "skill"
    scripts.mkdir()
    _exe(bin_dir / "docker", DOCKER_STUB)
    _exe(bin_dir / "curl", LOGGING_STUB.format(name="curl"))
    _exe(bin_dir / "ffmpeg", LOGGING_STUB.format(name="ffmpeg"))
    _exe(tmp_path / "opentr.sh", OPENTR_STUB)
    _exe(scripts / "capture-group.sh", CAPTURE_GROUP_STUB)
    _exe(scripts / "capture-gif.sh", LOGGING_STUB.format(name="capture-gif"))
    _exe(scripts / "capture.py", "")
    py = _exe(tmp_path / "py", LOGGING_STUB.format(name="py"))
    bundle = tmp_path / "bundle-2026"
    bundle.mkdir()
    return {
        "bin": bin_dir,
        "state": state,
        "scripts": scripts,
        "opentr": tmp_path / "opentr.sh",
        "py": py,
        "bundle": bundle,
        "log": tmp_path / "calls.log",
    }


def _run(rig: dict[str, Path], *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": f"{rig['bin']}:{os.environ['PATH']}",
        "HOME": str(rig["log"].parent),
        "STUB_LOG": str(rig["log"]),
        "STUB_STATE": str(rig["state"]),
        "DOCS_OPENTR": str(rig["opentr"]),
        "DOCS_SKILL_SCRIPTS": str(rig["scripts"]),
        "DOCS_PYTHON": str(rig["py"]),
        "E2E_ADMIN_PASSWORD": SECRET,
        **extra,
    }
    return subprocess.run(
        [str(WRAPPER), *args], capture_output=True, text=True, timeout=60, env=env, check=False
    )


def _calls(rig: dict[str, Path]) -> list[str]:
    return rig["log"].read_text().splitlines() if rig["log"].exists() else []


def _index(calls: list[str], prefix: str) -> int:
    return next(i for i, line in enumerate(calls) if line.startswith(prefix))


def test_help_documents_every_option(rig: dict[str, Path]) -> None:
    result = _run(rig, "--help")
    assert result.returncode == 0
    for flag in ("--bundle", "--groups", "--keep-stack", "--dry-run", "--no-gif", "--port-offset"):
        assert flag in result.stdout
    assert not _calls(rig)


def test_dry_run_prints_the_plan_and_runs_nothing(rig: dict[str, Path]) -> None:
    result = _run(rig, "--dry-run", "--bundle", str(rig["bundle"]))
    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    for step in (
        "start dev --fresh docs",
        "--with-mock-llm",
        "demo_seed import",
        "capture-group.sh",
        "capture-gif.sh",
        "fresh-destroy docs --yes --keep-images",
    ):
        assert step in out
    assert SECRET not in out + result.stderr
    assert not _calls(rig), "a dry run called a stub"


def test_a_missing_bundle_is_a_usage_error_before_anything_starts(rig: dict[str, Path]) -> None:
    no_input = _run(rig)
    assert no_input.returncode == 2 and "no seed bundle" in no_input.stderr
    gone = _run(rig, "--bundle", str(rig["bundle"] / "missing"))
    assert gone.returncode == 2 and "seed bundle not found" in gone.stderr
    assert not _calls(rig)


def test_unknown_group_is_refused(rig: dict[str, Path]) -> None:
    result = _run(rig, "--bundle", str(rig["bundle"]), "--groups", "none,bogus")
    assert result.returncode == 2 and "unknown group" in result.stderr


def test_full_run_order_and_teardown(rig: dict[str, Path]) -> None:
    result = _run(rig, "--bundle", str(rig["bundle"]))
    assert result.returncode == 0, result.stdout + result.stderr
    calls = _calls(rig)
    order = [
        _index(calls, "opentr start dev --fresh docs --port-offset 400 --with-mock-llm"),
        _index(calls, "docker cp"),
        _index(calls, "capture-group none --seed-bundle bundle-2026"),
        _index(calls, "capture-group llm"),
        _index(calls, "capture-gif"),
        _index(calls, "py"),
        _index(calls, "opentr fresh-destroy docs --yes --keep-images"),
    ]
    assert order == sorted(order)
    assert SECRET not in "\n".join(calls) + result.stdout + result.stderr
    assert not (rig["state"] / "up").exists(), "the stack was left up"


def test_a_failing_group_still_destroys_the_stack(rig: dict[str, Path]) -> None:
    result = _run(rig, "--bundle", str(rig["bundle"]), STUB_FAIL_GROUP="llm")
    assert result.returncode == 1 and "group llm failed" in result.stderr
    calls = _calls(rig)
    assert not any(c.startswith("capture-gif") for c in calls)
    assert any(c.startswith("opentr fresh-destroy docs") for c in calls)


def test_keep_stack_leaves_the_stack_up(rig: dict[str, Path]) -> None:
    result = _run(rig, "--bundle", str(rig["bundle"]), "--keep-stack", "--no-gif")
    assert result.returncode == 0, result.stdout + result.stderr
    calls = _calls(rig)
    assert not any("fresh-destroy" in c for c in calls)
    assert not any(c.startswith("capture-gif") for c in calls)
    assert (rig["state"] / "up").exists()


def test_an_existing_project_is_refused_and_left_alone(rig: dict[str, Path]) -> None:
    (rig["state"] / "up").touch()
    result = _run(rig, "--bundle", str(rig["bundle"]))
    assert result.returncode == 1 and "already exists" in result.stderr
    assert not any(c.startswith("opentr") for c in _calls(rig))
    assert (rig["state"] / "up").exists()


def test_the_manifest_run_leaves_the_gif_to_capture_gif() -> None:
    result = subprocess.run(
        [
            sys.executable,
            str(SKILL_SCRIPTS / "capture.py"),
            "--manifest",
            str(REPO_ROOT / "docs-site/static/img/screenshots/shots.toml"),
            "--dry-run",
            "--requires",
            "none",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "shot:" in result.stdout
    assert ".gif" not in result.stdout, "the GIF would be screenshotted as a PNG"
