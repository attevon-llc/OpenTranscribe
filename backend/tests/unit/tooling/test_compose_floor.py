"""Every launcher refuses a Docker Compose older than 2.24.0 before it changes anything (FX-1k, F5).

``docker-compose.yml`` uses ``env_file`` with ``required:``, which Compose parses from 2.24.0. The
manager had the check (``ot_compose_version_ok``); the one-line installer, the offline installer
and the offline manager only asked whether Compose exists, so an old Compose failed later with a
parse error and no remedy.

The manager's function is the one implementation. The offline package gets it through
``scripts/layout-migration.sh`` (the manager's block, written in by the builder). The one-line
installer is downloaded and run alone, so it keeps one copy; the parity test fails if the two differ.
"""

from __future__ import annotations

import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from tests.unit.support._shell_extract import INSTALLER
from tests.unit.support._shell_extract import MANAGER
from tests.unit.support._shell_extract import extract_function
from tests.unit.support._shell_extract import requires_install_scripts

pytestmark = requires_install_scripts

REPO_ROOT = Path(__file__).resolve().parents[4]
OFFLINE_INSTALLER = REPO_ROOT / "scripts" / "ops" / "install-offline-package.sh"
OFFLINE_MANAGER = REPO_ROOT / "scripts" / "ops" / "opentr-offline.sh"
FLOOR = "2.24.0"
_BLOCK = re.compile(
    r"^# --- BEGIN layout-migration ---$.*?^# --- END layout-migration ---$", re.M | re.S
)


def _floor_definition(script: Path) -> str:
    """The floor variable and the check, as one script defines them."""
    text = script.read_text(encoding="utf-8")
    version = re.search(r'^OT_COMPOSE_MIN_VERSION="[^"]+"$', text, re.M)
    assert version, f"{script.name} does not define OT_COMPOSE_MIN_VERSION"
    return version.group(0) + "\n" + extract_function(script, "ot_compose_version_ok")


def _stub_docker(tmp_path: Path, version: str) -> Path:
    """A `docker` on PATH that reports one Compose version and logs every other call."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    log = tmp_path / "docker.log"
    stub = bin_dir / "docker"
    stub.write_text(
        "#!/bin/bash\n"
        f'if [ "$1 $2 $3" = "compose version --short" ]; then echo "{version}"; exit 0; fi\n'
        f'echo "$*" >>"{log}"\n'
        "exit 0\n"
    )
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    return bin_dir


def _check(script: Path, tmp_path: Path, version: str) -> subprocess.CompletedProcess[str]:
    bin_dir = _stub_docker(tmp_path, version)
    snippet = "RED=''; YELLOW=''; NC=''\n" + _floor_definition(script) + "\not_compose_version_ok\n"
    return subprocess.run(
        ["bash", "-c", snippet],
        capture_output=True,
        text=True,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        timeout=30,
        check=False,
    )


@pytest.mark.parametrize("script", [MANAGER, INSTALLER], ids=lambda p: p.name)
@pytest.mark.parametrize(("version", "ok"), [("2.23.9", False), ("2.24.0", True), ("v5.8.1", True)])
def test_the_check_refuses_below_the_floor_and_passes_at_or_above_it(
    script: Path, version: str, ok: bool, tmp_path: Path
):
    proc = _check(script, tmp_path, version)
    assert (proc.returncode == 0) is ok, proc.stderr
    if not ok:
        assert f"older than {FLOOR}" in proc.stderr
        assert proc.stdout == ""


def test_the_one_line_installer_carries_the_managers_check_unchanged():
    def body(script: Path) -> str:
        return re.sub(r"^\s+", "", _floor_definition(script), flags=re.M)

    assert body(INSTALLER) == body(MANAGER)


def test_the_one_line_installer_checks_the_floor_in_check_dependencies():
    body = extract_function(INSTALLER, "check_dependencies")
    assert "ot_compose_version_ok || exit 1" in body


def test_the_floor_check_sits_in_the_block_the_offline_package_ships():
    block = _BLOCK.search(MANAGER.read_text(encoding="utf-8"))
    assert block
    assert "ot_compose_version_ok() {" in block.group(0)


def test_the_offline_installer_checks_the_floor_before_it_loads_or_installs_anything():
    body = extract_function(OFFLINE_INSTALLER, "main")
    steps = [line.strip() for line in body.splitlines()]
    assert steps.index("migrate_existing_install") < steps.index("load_docker_images")
    assert "ot_compose_version_ok" in extract_function(
        OFFLINE_INSTALLER, "migrate_existing_install"
    )


@pytest.mark.parametrize("command", ["start", "restart"])
def test_the_offline_manager_refuses_an_old_compose_before_it_starts_anything(
    command: str, tmp_path: Path
):
    install = tmp_path / "install"
    (install / "scripts").mkdir(parents=True)
    for name in ("docker-compose.yml", "deploy/compose/docker-compose.offline.yml", ".env"):
        (install / name).parent.mkdir(parents=True, exist_ok=True)
        (install / name).write_text("services: {}\n" if name.endswith(".yml") else "A=1\n")
    block = _BLOCK.search(MANAGER.read_text(encoding="utf-8"))
    assert block
    (install / "scripts" / "layout-migration.sh").write_text(block.group(0) + "\n")
    (install / "scripts" / "lib").mkdir()
    for name in ("log.sh", "secrets.sh"):
        shutil.copy(REPO_ROOT / "scripts" / "lib" / name, install / "scripts" / "lib" / name)
    script = tmp_path / "opentr.sh"
    script.write_text(
        OFFLINE_MANAGER.read_text(encoding="utf-8").replace(
            'INSTALL_DIR="/opt/opentranscribe"', f'INSTALL_DIR="{install}"', 1
        )
    )
    bin_dir = _stub_docker(tmp_path, "2.20.0")

    proc = subprocess.run(
        ["bash", str(script), command],
        capture_output=True,
        text=True,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        cwd=tmp_path,
        timeout=60,
        check=False,
    )

    assert proc.returncode != 0
    assert f"older than {FLOOR}" in proc.stderr
    log = tmp_path / "docker.log"
    assert not log.exists() or log.read_text() == "", "docker was called after the refusal"


def test_the_offline_manager_names_the_remedy_when_the_block_is_missing(tmp_path: Path):
    install = tmp_path / "install"
    install.mkdir()
    script = tmp_path / "opentr.sh"
    script.write_text(
        OFFLINE_MANAGER.read_text(encoding="utf-8").replace(
            'INSTALL_DIR="/opt/opentranscribe"', f'INSTALL_DIR="{install}"', 1
        )
    )
    proc = subprocess.run(
        ["bash", str(script), "help"],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
        timeout=60,
        check=False,
    )
    assert proc.returncode != 0
    assert "scripts/layout-migration.sh is missing" in proc.stderr
    assert shutil.which("bash")
