"""Tests for ``scripts/release-tests/lib/raw-mirror.sh``, the curl wrapper Scenario B puts first on
PATH for the SOURCE release's script (the 0.6.x manager has the raw URL written into it).

The real curl is a fake that records its arguments, so nothing touches the network.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
LIB = ROOT / "scripts" / "release-tests" / "lib" / "raw-mirror.sh"
PROJECT = "https://raw.githubusercontent.com/attevon-llc/OpenTranscribe"
LOCAL = "https://127.0.0.1:43211"
OTHER = "https://api.github.com/repos/attevon-llc/OpenTranscribe"


def _bash(script: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/")}
    merged.update(env or {})
    return subprocess.run(
        ["bash", "-c", f"source {LIB}\n{script}"],
        capture_output=True,
        text=True,
        env=merged,
        timeout=30,
        check=False,
    )


def _rewrite(url: str, **env: str) -> str:
    result = subprocess.run(
        ["bash", "-c", f'source {LIB}\nrm_rewrite_url "$1"', "bash", url],
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"], **env},
        timeout=30,
        check=True,
    )
    return result.stdout.strip()


def test_project_raw_url_is_sent_to_the_local_server_with_the_same_path():
    got = _rewrite(f"{PROJECT}/v0.7.0/release-manifest.txt", OPENTRANSCRIBE_RAW_BASE=LOCAL)
    assert got == f"{LOCAL}/v0.7.0/release-manifest.txt"


def test_another_host_is_passed_through_untouched():
    url = f"{OTHER}/releases/latest"
    assert _rewrite(url, OPENTRANSCRIBE_RAW_BASE=LOCAL) == url
    assert _rewrite("https://example.org/OpenTranscribe/v1/x", OPENTRANSCRIBE_RAW_BASE=LOCAL) == (
        "https://example.org/OpenTranscribe/v1/x"
    )


def test_a_non_url_argument_is_passed_through_untouched():
    assert _rewrite("-fsSL", OPENTRANSCRIBE_RAW_BASE=LOCAL) == "-fsSL"


def test_without_a_local_base_nothing_is_rewritten():
    url = f"{PROJECT}/v0.7.0/release-manifest.txt"
    assert _rewrite(url) == url


def test_ref_override_points_an_unpinned_install_at_the_tree_under_test():
    got = _rewrite(
        f"{PROJECT}/master/docker-compose.yml",
        OPENTRANSCRIBE_RAW_BASE=LOCAL,
        OT_RAW_MIRROR_REF="v0.7.0",
    )
    assert got == f"{LOCAL}/v0.7.0/docker-compose.yml"


def test_ref_override_keeps_a_nested_path():
    got = _rewrite(
        f"{PROJECT}/v0.6.1/scripts/common.sh",
        OPENTRANSCRIBE_RAW_BASE=LOCAL,
        OT_RAW_MIRROR_REF="v0.7.0",
    )
    assert got == f"{LOCAL}/v0.7.0/scripts/common.sh"


def _fake_curl(directory: Path, log: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    fake = directory / "curl"
    fake.write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" > "{log}"\n')
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)


def _run_shim(tmp_path: Path, args: list[str], env: dict[str, str]) -> list[str]:
    real, shim, log = tmp_path / "real", tmp_path / "shim", tmp_path / "argv.txt"
    _fake_curl(real, log)
    path = f"{real}:{os.environ['PATH']}"
    script = f'rm_install_shim "{shim}" && rm_run_with_shim "{shim}" curl "$@"'
    subprocess.run(
        ["bash", "-c", f"source {LIB}\n{script}", "bash", *args],
        env={"PATH": path, **env},
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return log.read_text().splitlines()


def test_the_wrapper_rewrites_only_the_project_url_and_calls_the_real_curl(tmp_path):
    argv = _run_shim(
        tmp_path,
        ["-fsSL", f"{PROJECT}/v0.7.0/release-manifest.txt", "-o", "out.txt"],
        {"OPENTRANSCRIBE_RAW_BASE": LOCAL},
    )
    assert argv == ["-fsSL", f"{LOCAL}/v0.7.0/release-manifest.txt", "-o", "out.txt"]


def test_the_wrapper_leaves_another_host_alone(tmp_path):
    argv = _run_shim(
        tmp_path, ["-fsS", f"{OTHER}/releases/latest"], {"OPENTRANSCRIBE_RAW_BASE": LOCAL}
    )
    assert argv == ["-fsS", f"{OTHER}/releases/latest"]


def test_installing_without_a_running_local_source_fails_closed(tmp_path):
    result = _bash(f'rm_install_shim "{tmp_path}/shim"')
    assert result.returncode == 1
    assert "rls_start" in result.stderr
    assert not (tmp_path / "shim" / "curl").exists()


@pytest.mark.parametrize("starter", ["http.server", "nohup", "python3", "&\n"])
def test_the_library_starts_no_server_of_its_own(starter):
    code = "\n".join(
        line for line in LIB.read_text().splitlines() if not line.lstrip().startswith("#")
    )
    assert starter not in code
