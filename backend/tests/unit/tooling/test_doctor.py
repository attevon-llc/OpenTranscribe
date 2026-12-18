"""``doctor``: read-only checks with one printed fix each, the same in both CLIs (plan 05, FP-4 step 5).

``scripts/lib/doctor.sh`` holds the checks; ``opentranscribe.sh doctor`` and ``opentr.sh doctor``
call it. It checks the Docker and Compose versions (2.24.0), the GPU and driver, free disk, the
ports, the model cache, ``/health/ready``, the active footprint against the host and the manifest
closure, exits non-zero when a check fails, and changes nothing. Each case runs the real scripts
in a scratch install with ``docker``, ``nvidia-smi`` and ``curl`` stubbed on ``PATH``.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

from tests.unit.tooling.test_footprint_cli import manager
from tests.unit.tooling.test_footprint_cli import opentr
from tests.unit.tooling.test_footprint_cli import tree
from tests.unit.tooling.test_footprint_cli import write_env

REPO_ROOT = Path(__file__).resolve().parents[4]
CLIS = [manager, opentr]


def ready(tmp_path: Path, *, up: bool) -> None:
    curl = tmp_path / "bin" / "curl"
    curl.write_text(f"#!/bin/bash\nexit {0 if up else 7}\n", encoding="utf-8")
    curl.chmod(0o755)


def healthy_install(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """Everything a check looks for is present: the API answers, models and every listed file exist."""
    root, env = tree(tmp_path)
    write_env(root, ["REDIS_PASSWORD=x"])
    (root / "models" / "engine").mkdir(parents=True)
    (root / "release-manifest.txt").write_text(
        "# a comment\ndocker-compose.yml\nscripts/lib/doctor.sh\texec\n", encoding="utf-8"
    )
    ready(tmp_path, up=True)
    return root, {**env, "DOCTOR_MIN_FREE_GB": "0"}


def snapshot(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


@pytest.mark.parametrize("cli", CLIS)
def test_a_healthy_install_passes_every_check(tmp_path: Path, cli) -> None:
    root, env = healthy_install(tmp_path)

    proc = cli(root, env, "doctor")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    for name in ("Docker Compose 2.29.1", "GPU:", "Disk:", "Services:", "Ports:", "Model cache:"):
        assert f"✓ {name}" in proc.stdout, proc.stdout
    assert "Footprint: standard" in proc.stdout
    assert "✓ Manifest: every listed file is present" in proc.stdout
    assert "✗" not in proc.stdout


@pytest.mark.parametrize("cli", CLIS)
def test_a_failed_check_exits_non_zero_with_its_fix(tmp_path: Path, cli) -> None:
    root, env = healthy_install(tmp_path)
    ready(tmp_path, up=False)

    proc = cli(root, env, "doctor")

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "✗ Services: http://localhost:5174/health/ready is not ready" in proc.stdout
    assert "fix: ./" in proc.stdout and " start, then " in proc.stdout


@pytest.mark.parametrize("cli", CLIS)
def test_doctor_changes_nothing(tmp_path: Path, cli) -> None:
    root, env = healthy_install(tmp_path)
    ready(tmp_path, up=False)
    before = snapshot(root)

    cli(root, env, "doctor")

    assert snapshot(root) == before
    calls = (tmp_path / "docker.calls").read_text().splitlines()
    assert calls and all(c in ("info", "compose version --short") for c in calls), calls


def test_a_file_missing_from_the_install_fails_the_manifest_check(tmp_path: Path) -> None:
    root, env = healthy_install(tmp_path)
    (root / "scripts" / "lib" / "doctor.sh").rename(root / "doctor.sh.moved")
    shim = root / "scripts" / "lib" / "doctor.sh"
    shim.write_text(". ./doctor.sh.moved\n", encoding="utf-8")
    manifest = root / "release-manifest.txt"
    manifest.write_text(manifest.read_text() + "nginx/site.conf.template\n", encoding="utf-8")

    proc = manager(root, env, "doctor")

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "✗ Manifest: missing nginx/site.conf.template" in proc.stdout
    assert "fix: ./opentranscribe.sh update-full" in proc.stdout


def test_an_unknown_footprint_fails_with_the_command_that_fixes_it(tmp_path: Path) -> None:
    root, env = healthy_install(tmp_path)
    write_env(root, ["REDIS_PASSWORD=x", "OT_FOOTPRINT=huge"])

    proc = manager(root, env, "doctor")

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "✗ Footprint: footprint: unknown footprint 'huge'" in proc.stdout
    assert "fix: ./opentranscribe.sh footprint set <tiny small standard>" in proc.stdout


def test_an_old_compose_fails_the_docker_check(tmp_path: Path) -> None:
    root, env = healthy_install(tmp_path)
    docker = tmp_path / "bin" / "docker"
    docker.write_text(docker.read_text().replace("echo 2.29.1", "echo 2.23.3"), encoding="utf-8")

    proc = opentr(root, env, "doctor")

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "✗ Docker Compose 2.23.3 is older than 2.24.0" in proc.stdout


def test_the_closure_reaches_the_doctor_library_from_the_manager() -> None:
    """test_install_closure.py fails when the manifest row goes: the manager sources the file."""
    from tests.unit.tooling.test_install_closure import follow
    from tests.unit.tooling.test_install_closure import manifest_paths

    assert "scripts/lib/doctor.sh" in follow("opentranscribe.sh")
    assert "scripts/lib/doctor.sh" in manifest_paths()


def test_doctor_takes_no_arguments_in_opentr(tmp_path: Path) -> None:
    root, env = healthy_install(tmp_path)

    proc = subprocess.run(
        ["bash", "opentr.sh", "doctor", "--fix"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert proc.returncode == 2, proc.stdout + proc.stderr
