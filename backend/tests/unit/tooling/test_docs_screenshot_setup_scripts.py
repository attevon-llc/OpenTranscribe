"""The docs-screenshots setup scripts: dry run, refusals, and a fake-stack setup/undo round trip.

Each script in ``.claude/skills/docs-screenshots/setup/`` takes ``--undo`` and ``--dry-run``. Here
``docker`` and ``curl`` are stubs on PATH that log every call, so nothing touches a stack.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
SETUP = REPO_ROOT / ".claude" / "skills" / "docs-screenshots" / "setup"
SCRIPTS = ("mock-llm.sh", "share.sh", "watch.sh", "mic.sh", "grafana.sh")
SECRET = "s3cr3t-never-printed"

DOCKER_STUB = """#!/usr/bin/env bash
echo "docker $*" >>"$STUB_LOG"
case "$1" in
  ps) [ -n "${STUB_NO_STACK:-}" ] || echo abc123 ;;
  port) echo "0.0.0.0:5999" ;;
esac
"""

CURL_STUB = """#!/usr/bin/env bash
echo "curl $*" >>"$STUB_LOG"
cat >/dev/null 2>&1 || true
case "$*" in
  *auth/token*) echo '{"access_token": "tok"}' ;;
  *) echo '{"uuid": "11111111-1111-1111-1111-111111111111"}' ;;
esac
"""


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in (("docker", DOCKER_STUB), ("curl", CURL_STUB)):
        stub = bin_dir / name
        stub.write_text(body)
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    return {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "STUB_LOG": str(tmp_path / "calls.log"),
        "HOME": str(tmp_path),
        "E2E_ADMIN_PASSWORD": SECRET,
        "GRAFANA_PASSWORD": SECRET,
        "MINIO_ROOT_PASSWORD": SECRET,
        **extra,
    }


def _run(script: str, tmp_path: Path, *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(SETUP / script), *args],
        capture_output=True,
        text=True,
        timeout=60,
        env=_env(tmp_path, **extra),
        check=False,
    )


@pytest.mark.parametrize("script", SCRIPTS)
def test_dry_run_prints_setup_and_undo_and_runs_nothing(script: str, tmp_path: Path) -> None:
    result = _run(script, tmp_path, "--dry-run", STUB_NO_STACK="1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "setup" in result.stdout and "undo (--undo)" in result.stdout
    assert SECRET not in result.stdout + result.stderr
    assert not (tmp_path / "calls.log").exists(), "a dry run called docker or curl"


@pytest.mark.parametrize("script", SCRIPTS)
def test_refuses_without_a_running_capture_stack(script: str, tmp_path: Path) -> None:
    result = _run(script, tmp_path, STUB_NO_STACK="1")
    assert result.returncode == 1
    assert "no running backend" in result.stderr


def test_mock_llm_refuses_a_stack_without_the_mock_overlay(tmp_path: Path) -> None:
    env = _env(tmp_path)
    (tmp_path / "bin" / "docker").write_text(
        DOCKER_STUB.replace(
            'ps) [ -n "${STUB_NO_STACK:-}" ] || echo abc123 ;;',
            'ps) case "$*" in *service=mock-llm*) ;; *) echo abc123 ;; esac ;;',
        )
    )
    result = subprocess.run(
        [str(SETUP / "mock-llm.sh")],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        check=False,
    )
    assert result.returncode == 1
    assert "--with-mock-llm" in result.stderr


def test_mock_llm_setup_then_undo_round_trip(tmp_path: Path) -> None:
    env = {"DOCS_SHOT_FILE_UUIDS": "f1 f2", "DOCS_FRESH_NAME": "t1"}
    setup = _run("mock-llm.sh", tmp_path, **env)
    assert setup.returncode == 0, setup.stderr
    log = (tmp_path / "calls.log").read_text()
    assert log.count("/llm-settings") == 2 + 2
    assert log.count("/summarize") == 2
    assert "otfresh-t1" in log
    undo = _run("mock-llm.sh", tmp_path, "--undo", **env)
    assert undo.returncode == 0, undo.stderr
    log = (tmp_path / "calls.log").read_text()
    assert "-X DELETE" in log and "/summary" in log and "/llm-settings/config/" in log
    assert SECRET not in log + setup.stdout + undo.stdout


def test_share_setup_then_undo_removes_users_and_group(tmp_path: Path) -> None:
    env = {"DOCS_FRESH_NAME": "t2"}
    assert _run("share.sh", tmp_path, **env).returncode == 0
    log = (tmp_path / "calls.log").read_text()
    assert log.count("/admin/users") == 2 and "/groups" in log
    assert _run("share.sh", tmp_path, "--undo", **env).returncode == 0
    log = (tmp_path / "calls.log").read_text()
    assert log.count("-X DELETE") >= 3
    assert not (REPO_ROOT / ".claude/tmp/docs-screenshots/otfresh-t2/share.state").exists()


def test_mic_writes_and_removes_the_chromium_switches(tmp_path: Path) -> None:
    env = {"DOCS_FRESH_NAME": "t3"}
    assert _run("mic.sh", tmp_path, **env).returncode == 0
    mic_env = REPO_ROOT / ".claude/tmp/docs-screenshots/otfresh-t3/mic.env"
    text = mic_env.read_text()
    for switch in (
        "--use-fake-ui-for-media-stream",
        "--use-fake-device-for-media-stream",
        "--use-file-for-fake-audio-capture=",
    ):
        assert switch in text
    assert _run("mic.sh", tmp_path, "--undo", **env).returncode == 0
    assert not mic_env.exists()
