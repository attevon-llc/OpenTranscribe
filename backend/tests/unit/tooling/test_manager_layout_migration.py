"""The 0.7.0 manager moves an install to the new layout once, with a backup first (plan 04, UPG-2).

``migrate_install_layout`` runs from ``update-full``, ``start``, ``restart`` and the offline
installer. It archives every root overlay an older release shipped and this one does not, and every
file the previous manifest listed that the new one drops, into ``backups/layout-<UTC time>/``. It
stops the stack with ``down --remove-orphans`` (offline: through the install's own ``opentr.sh
stop``) and never ``-v``, refuses a Compose older than 2.24.0
before it changes anything, and a second run changes nothing. ``update-full`` hands over to the
script it downloaded, and the upgrade waits for ``/health/ready``, not ``/health``.

Each case runs the real functions lifted out of the scripts, with ``docker`` (and ``curl``) as a
stub on ``PATH`` that logs its arguments, the way ``tests/unit/tooling/manager_update_stub.py`` runs
``update``.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from tests.unit.support._shell_extract import MANAGER
from tests.unit.support._shell_extract import extract_function
from tests.unit.support._shell_extract import extract_functions
from tests.unit.support._shell_extract import requires_install_scripts

pytestmark = requires_install_scripts

REPO_ROOT = Path(__file__).resolve().parents[4]
OFFLINE_INSTALLER = REPO_ROOT / "scripts" / "ops" / "install-offline-package.sh"
OFFLINE_BUILDER = REPO_ROOT / "scripts" / "build" / "build-offline-package.sh"
MANIFEST = REPO_ROOT / "release-manifest.txt"

# Every root overlay release-manifest.txt listed at v0.5.0, v0.5.1, v0.6.0 and v0.6.1, plus the
# overlays the offline installer of those tags copied (`git show <tag>:<file>`, read 2026-12-17).
# The last four of the first group are the ones no current release ships.
OLD_RELEASE_OVERLAYS = {
    "docker-compose.prod.yml",  # move-map: keep
    "docker-compose.gpu.yml",  # move-map: keep
    "docker-compose.gpu-scale.yml",  # move-map: keep
    "docker-compose.nginx.yml",  # move-map: keep
    "docker-compose.backup.yml",  # move-map: keep
    "docker-compose.scratch-tmpfs.yml",  # move-map: keep
    "docker-compose.lite.yml",  # move-map: keep
    "docker-compose.db-roles.yml",  # move-map: keep
    "docker-compose.gpu-split.yml",
    "docker-compose.blackwell.yml",
    "docker-compose.diar-native.yml",
    "docker-compose.diar-native-gpu.yml",
    "docker-compose.offline.yml",  # move-map: keep
}
REMOVED = ["docker-compose.blackwell.yml", "docker-compose.diar-native.yml"]
# Where this release ships it (decision D2); the same file at the root is the 0.6.x layout.
STILL_SHIPPED = "deploy/compose/docker-compose.prod.yml"
USER_OVERLAY = "docker-compose.my-site.yml"

BLOCK = re.compile(
    r"^# --- BEGIN layout-migration ---$.*?^# --- END layout-migration ---$", re.M | re.S
)


def _block(script: Path) -> str:
    match = BLOCK.search(script.read_text(encoding="utf-8"))
    assert match, f"the layout-migration block is missing from {script.name}"
    return match.group(0)


def _fake_bin(tmp_path: Path, compose_version: str = "2.29.1") -> Path:
    """A ``docker`` that logs each call and, at ``down``, what the backup folder holds by then."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    docker = bin_dir / "docker"
    docker.write_text(
        "#!/bin/bash\n"
        f'echo "$*" >> "{tmp_path}/docker.calls"\n'
        'case "$*" in\n'
        f'  "compose version --short") echo "{compose_version}" ;;\n'
        '  *" down"*)\n'
        f'    {{ ls -A backups/layout-*/ 2>/dev/null; ls -A; }} > "{tmp_path}/at-down.txt" ;;\n'
        "esac\n"
        "exit 0\n"
    )
    docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
    return bin_dir


def _calls(tmp_path: Path) -> list[str]:
    log = tmp_path / "docker.calls"
    return log.read_text().splitlines() if log.exists() else []


def _old_install(tmp_path: Path) -> Path:
    """An install with the 0.6.x layout: root overlays, a user overlay, .env, this tree's manifest."""
    install = tmp_path / "install"
    install.mkdir()
    (install / ".env").write_text("REDIS_PASSWORD=s3cret # kept\nOT_IMAGE_TAG=v0.6.1\n")
    (install / "docker-compose.yml").write_text("services: {}\n")
    for name in [*REMOVED, STILL_SHIPPED, USER_OVERLAY]:
        (install / name).parent.mkdir(parents=True, exist_ok=True)
        (install / name).write_text(f"# {name}\n")
    (install / "release-manifest.txt").write_text(MANIFEST.read_text(encoding="utf-8"))
    return install


def _run_migration(tmp_path: Path, install: Path, previous: str = "", version: str = "2.29.1"):
    bin_dir = _fake_bin(tmp_path, version)
    snippet = f"""
RED=''; YELLOW=''; GREEN=''; BLUE=''; NC=''
OT_STOP_GRACE_GPU=30
apply_deployment_pins() {{ :; }}
get_compose_files() {{ echo "-f docker-compose.yml -f {STILL_SHIPPED}"; }}
ensure_engine_secret() {{ :; }}
{extract_functions(MANAGER, ["ot_drain_gpu_workers", "layout_stop_stack"])}
{_block(MANAGER)}
migrate_install_layout release-manifest.txt "{previous}" layout_stop_stack
echo "RC:$?"
"""
    proc = subprocess.run(
        ["bash", "-c", snippet],
        capture_output=True,
        text=True,
        cwd=install,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        check=False,
    )
    return proc.stdout + proc.stderr


def _tree(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _backups(install: Path) -> list[Path]:
    return sorted((install / "backups").glob("layout-*"))


def test_the_old_layout_is_archived(tmp_path: Path):
    install = _old_install(tmp_path)
    env_before = (install / ".env").read_bytes()

    out = _run_migration(tmp_path, install)

    assert "RC:0" in out, out
    [backup] = _backups(install)
    for name in REMOVED:
        assert not (install / name).exists(), out
        assert (backup / name).read_text() == f"# {name}\n"
    assert (install / STILL_SHIPPED).exists(), "an overlay this release still ships must stay"
    assert (install / USER_OVERLAY).exists(), "a file no release shipped is the user's and stays"
    assert (install / "docker-compose.yml").exists()
    assert (install / ".env").read_bytes() == env_before, ".env must never be edited"
    assert (backup / ".env").read_bytes() == env_before


@pytest.mark.parametrize("marker", ["dir", "file"])
def test_a_git_checkout_is_never_migrated(tmp_path: Path, marker: str):
    """A dev checkout tracks deploy/compose/docker-compose.offline.yml: starting from it must not move or stop anything."""
    install = _old_install(tmp_path)
    if marker == "dir":
        (install / ".git").mkdir()
    else:  # a linked worktree has a `.git` file
        (install / ".git").write_text("gitdir: /elsewhere\n")
    before = _tree(install)

    out = _run_migration(tmp_path, install)

    assert "RC:0" in out, out
    assert _tree(install) == before
    assert _backups(install) == []
    assert [c for c in _calls(tmp_path) if " down" in c] == []


def test_only_the_run_folder_is_private_not_backups_itself(tmp_path: Path):
    """deploy/compose/docker-compose.backup.yml bind-mounts ./backups for another uid, so it keeps the normal umask."""
    install = _old_install(tmp_path)

    out = _run_migration(tmp_path, install)

    assert "RC:0" in out, out
    [backup] = _backups(install)
    assert stat.S_IMODE(backup.stat().st_mode) == 0o700
    assert stat.S_IMODE((install / "backups").stat().st_mode) & 0o055 == 0o055


def test_a_second_run_changes_nothing(tmp_path: Path):
    install = _old_install(tmp_path)
    assert "RC:0" in _run_migration(tmp_path, install)
    after_first = _tree(install)
    downs = [c for c in _calls(tmp_path) if " down" in c]

    out = _run_migration(tmp_path, install)

    assert "RC:0" in out, out
    assert _tree(install) == after_first
    assert len(_backups(install)) == 1
    assert [c for c in _calls(tmp_path) if " down" in c] == downs, (
        "nothing to move, nothing stopped"
    )


def test_a_backup_exists_before_any_move(tmp_path: Path):
    install = _old_install(tmp_path)

    _run_migration(tmp_path, install)

    seen = (tmp_path / "at-down.txt").read_text().splitlines()
    assert ".env" in seen, "the .env copy must exist before the stack is stopped"
    # The backup listing comes first, then the install root: each name twice means copied, not moved.
    for name in REMOVED:
        assert seen.count(name) == 2, seen


def test_no_volume_flag_reaches_docker(tmp_path: Path):
    install = _old_install(tmp_path)

    _run_migration(tmp_path, install)

    calls = _calls(tmp_path)
    downs = [c for c in calls if re.search(r"\bdown\b", c)]
    assert downs == [f"compose -f docker-compose.yml -f {STILL_SHIPPED} down --remove-orphans"]
    for call in calls:
        assert not re.search(r"(^|\s)(-v|--volumes)(\s|=|$)", call), call


@pytest.mark.parametrize("version", ["2.23.3", "v2.20.0", "1.29.2", ""])
def test_an_old_compose_stops_the_run_before_any_change(tmp_path: Path, version: str):
    install = _old_install(tmp_path)
    before = _tree(install)

    out = _run_migration(tmp_path, install, version=version)

    assert "RC:1" in out, out
    assert "2.24.0" in out, out
    assert _tree(install) == before
    assert not [c for c in _calls(tmp_path) if " down" in c]


@pytest.mark.parametrize("version", ["2.24.0", "v2.24.0", "2.24.0-desktop.1", "2.30.3"])
def test_a_new_enough_compose_passes(tmp_path: Path, version: str):
    """Control for the case above: the floor is 2.24.0, with or without a `v` or a suffix."""
    out = _run_migration(tmp_path, _old_install(tmp_path), version=version)
    assert "RC:0" in out, out


def test_a_path_dropped_from_the_manifest_lands_in_the_backup(tmp_path: Path):
    install = _old_install(tmp_path)
    (install / "scripts").mkdir()
    (install / "scripts" / "moved-away.sh").write_text("echo old\n")
    (install / "nginx").mkdir()
    (install / "nginx" / "site.conf").write_text("user edits\n")
    (install / "release-manifest.txt.previous").write_text(
        MANIFEST.read_text(encoding="utf-8")
        + "scripts/moved-away.sh\texec\n"
        + "nginx/site.conf\tpreserve\n"
        + ".env\n"
        + "../outside.txt\n"
        + "docker-compose.yml\n"
    )
    (tmp_path / "outside.txt").write_text("not the install's\n")

    out = _run_migration(tmp_path, install, previous="release-manifest.txt.previous")

    assert "RC:0" in out, out
    [backup] = _backups(install)
    assert (backup / "scripts" / "moved-away.sh").read_text() == "echo old\n"
    assert not (install / "scripts" / "moved-away.sh").exists()
    assert (install / "nginx" / "site.conf").exists(), "a preserve entry is user-owned"
    assert (install / ".env").exists() and (install / "docker-compose.yml").exists()
    assert (tmp_path / "outside.txt").exists(), "nothing outside the install is touched"
    assert not (install / "release-manifest.txt.previous").exists(), "the previous list is consumed"
    assert (backup / "release-manifest.txt").exists()


def test_an_install_that_cannot_say_what_it_ships_keeps_every_file(tmp_path: Path):
    """Control: with no release-manifest.txt nothing can be called stale, so nothing moves."""
    install = _old_install(tmp_path)
    (install / "release-manifest.txt").unlink()
    before = _tree(install)

    out = _run_migration(tmp_path, install)

    assert "RC:0" in out, out
    assert _tree(install) == before


def test_the_fixed_overlay_list_names_every_overlay_an_older_release_shipped():
    block = _block(MANAGER)
    listed = set(
        re.findall(r"docker-compose\.[a-z0-9-]+\.yml", block.split("ot_compose_version_ok")[0])
    )
    assert listed >= OLD_RELEASE_OVERLAYS, sorted(OLD_RELEASE_OVERLAYS - listed)


def _packaged_block(tmp_path: Path) -> Path:
    """What build-offline-package.sh's own write_layout_migration puts into a package."""
    out = tmp_path / "package" / "scripts" / "layout-migration.sh"
    out.parent.mkdir(parents=True, exist_ok=True)
    snippet = (
        'print_error() { echo "ERROR: $*" >&2; }\n'
        + extract_function(OFFLINE_BUILDER, "write_layout_migration")
        + f'write_layout_migration "{out}"\n'
    )
    proc = subprocess.run(
        ["bash", "-c", snippet], capture_output=True, text=True, cwd=REPO_ROOT, check=False
    )
    assert proc.returncode == 0, proc.stderr
    return out


def test_the_offline_package_gets_the_managers_block_and_no_copy_is_kept(tmp_path: Path):
    """The package ships no opentranscribe.sh: the builder writes the block in, the installer sources it."""
    assert _packaged_block(tmp_path).read_text(encoding="utf-8") == _block(MANAGER) + "\n"
    assert not BLOCK.search(OFFLINE_INSTALLER.read_text(encoding="utf-8")), (
        "install-offline-package.sh holds its own copy of the block again"
    )
    installer = OFFLINE_INSTALLER.read_text(encoding="utf-8")
    assert '. "$SCRIPT_DIR/scripts/layout-migration.sh"' in installer


def test_the_offline_installer_refuses_a_package_without_the_block(tmp_path: Path):
    package = tmp_path / "package"
    (package / "scripts" / "lib").mkdir(parents=True)
    for name in ("log.sh", "host.sh", "secrets.sh", "streaming-optin.sh", "search-tokenizer.sh"):
        shutil.copy(REPO_ROOT / "scripts" / "lib" / name, package / "scripts" / "lib" / name)
    shutil.copy(OFFLINE_INSTALLER, package / "install.sh")
    proc = subprocess.run(
        ["bash", str(package / "install.sh")],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin"},
        timeout=60,
        check=False,
    )
    assert proc.returncode != 0
    assert "scripts/layout-migration.sh is missing from this package" in proc.stderr


# --- wiring: who calls it, and when -------------------------------------------------------------


@pytest.mark.parametrize("command", ["cmd_start", "cmd_restart"])
def test_start_and_restart_migrate_before_they_resolve_the_chain(command: str):
    body = extract_function(MANAGER, command)
    call = 'migrate_install_layout release-manifest.txt "" layout_stop_stack || exit 1'
    assert call in body, body
    assert body.index(call) < body.index("compose_files=$(get_compose_files)")


def test_the_offline_installer_migrates_before_it_installs_anything():
    main = extract_function(OFFLINE_INSTALLER, "main")
    assert main.index("migrate_existing_install") < main.index("load_docker_images")
    assert main.index("migrate_existing_install") < main.index("install_files")


def _run_offline_install(tmp_path: Path, *, front_end: bool) -> tuple[Path, str]:
    """Re-install over a 0.6.x offline install; with ``front_end``, its opentr.sh logs each call."""
    package = tmp_path / "package"
    (package / "config").mkdir(parents=True)
    for name in [
        "docker-compose.yml",
        "deploy/compose/docker-compose.offline.yml",
        "deploy/compose/docker-compose.gpu-scale.yml",
    ]:
        (package / "config" / name).parent.mkdir(parents=True, exist_ok=True)
        (package / "config" / name).write_text(f"# {name}\n")
    install = tmp_path / "opt"
    install.mkdir()
    (install / ".env").write_text("A=1\n")
    for name in [
        "docker-compose.yml",
        "docker-compose.offline.yml",  # move-map: keep
        "docker-compose.diar-native.yml",
        USER_OVERLAY,
    ]:
        (install / name).write_text(f"# {name}\n")
    if front_end:
        opentr = install / "opentr.sh"
        opentr.write_text(
            f'#!/bin/bash\necho "$*" >> "{tmp_path}/opentr.calls"\n'
            f'ls -A "{install}" > "{tmp_path}/at-stop.txt"\n'
        )
        opentr.chmod(0o755)
    bin_dir = _fake_bin(tmp_path)
    snippet = f"""
set -euo pipefail
RED=''; YELLOW=''; GREEN=''; BLUE=''; NC=''
INSTALL_DIR="{install}"
SCRIPT_DIR="{package}"
. "{_packaged_block(tmp_path)}"
{extract_functions(OFFLINE_INSTALLER, ["offline_stop_stack", "migrate_existing_install"])}
migrate_existing_install
echo "RC:$?"
"""
    proc = subprocess.run(
        ["bash", "-c", snippet],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        check=False,
    )
    return install, proc.stdout + proc.stderr


def test_the_offline_installer_archives_what_the_package_no_longer_installs(tmp_path: Path):
    install, out = _run_offline_install(tmp_path, front_end=True)

    assert "RC:0" in out, out
    [backup] = _backups(install)
    assert (backup / "docker-compose.diar-native.yml").exists()
    assert not (install / "docker-compose.diar-native.yml").exists()
    # The package installs the offline overlay under deploy/compose/ now, so the root copy goes too.
    assert (backup / "docker-compose.offline.yml").exists()  # move-map: keep
    assert not (install / "docker-compose.offline.yml").exists()  # move-map: keep
    assert (install / USER_OVERLAY).exists()
    # Stopped by the install's own front end, whose chain still names the overlay being retired,
    # before anything moved; no hand-built compose chain beside it.
    assert (tmp_path / "opentr.calls").read_text().splitlines() == ["stop"]
    assert "docker-compose.diar-native.yml" in (tmp_path / "at-stop.txt").read_text()
    assert not [c for c in _calls(tmp_path) if " down" in c]


def test_the_offline_installer_moves_nothing_when_no_front_end_can_stop_the_stack(tmp_path: Path):
    install, out = _run_offline_install(tmp_path, front_end=False)

    assert "RC:0" not in out, out
    assert "opentr.sh is missing" in out
    assert (install / "docker-compose.diar-native.yml").exists(), "nothing may move unstopped"
    assert not [c for c in _calls(tmp_path) if " down" in c]


def _offline_stop(tmp_path: Path, containers: list[str], fail: str = "") -> tuple[int, list[str]]:
    """``offline_stop_stack`` over fake ``<service> <id>`` containers; a stop naming ``fail`` fails.

    Returns the exit status and the calls in order."""
    install = tmp_path / "opt"
    install.mkdir()
    calls = tmp_path / "stop.calls"
    (install / "opentr.sh").write_text(f'#!/bin/bash\necho "front end $*" >> "{calls}"\n')
    (install / "opentr.sh").chmod(0o755)
    listing = "".join(f"{line}\\n" for line in containers)
    snippet = f"""
set -euo pipefail
INSTALL_DIR="{install}"
. "{_packaged_block(tmp_path)}"
print_warning() {{ echo "WARNING $*"; }}
docker() {{
  if [ "$1" = ps ]; then
    case "$*" in *"working_dir={install} --format"*) printf '{listing}' ;; esac
  else
    echo "docker $*" >> "{calls}"
    case " $* " in *" {fail or "nothing-fails"} "*) return 1 ;; esac
  fi
}}
{extract_function(OFFLINE_INSTALLER, "offline_stop_stack")}
offline_stop_stack
"""
    proc = subprocess.run(["bash", "-c", snippet], capture_output=True, text=True, check=False)
    return proc.returncode, calls.read_text().splitlines() if calls.exists() else []


def test_the_offline_installer_gives_the_old_database_its_grace(tmp_path: Path):
    """The installed opentr.sh and its containers predate the stop grace, so its ``down`` would
    SIGKILL postgres after 10 s. Nothing may still be writing when the database stops."""
    rc, calls = _offline_stop(
        tmp_path, ["backend b1", "postgres p1", "redis r1", "celery-worker w1", "minio m1"]
    )
    assert rc == 0, calls
    assert calls == ["docker stop -t 30 b1 w1", "docker stop -t 120 p1", "front end stop"]


def test_the_offline_installer_stops_each_database_container(tmp_path: Path):
    """Two postgres containers of one folder used to reach ``docker stop`` as one argument."""
    rc, calls = _offline_stop(tmp_path, ["postgres p1", "postgres p2"])
    assert rc == 0, calls
    assert calls == ["docker stop -t 120 p1", "docker stop -t 120 p2", "front end stop"]


@pytest.mark.parametrize("failing", ["b1", "p1"], ids=["application", "database"])
def test_a_failed_stop_does_not_abort_the_offline_install(tmp_path: Path, failing: str):
    rc, calls = _offline_stop(tmp_path, ["backend b1", "postgres p1", "postgres p2"], failing)
    assert rc == 0, calls
    assert calls[-2:] == ["docker stop -t 120 p2", "front end stop"], calls


def test_the_offline_installer_stops_nothing_by_hand_when_nothing_runs(tmp_path: Path):
    assert _offline_stop(tmp_path, []) == (0, ["front end stop"])


# --- update-full: the handover -------------------------------------------------------------------

_UPDATE_FULL_STUBS = """
RED=''; YELLOW=''; GREEN=''; BLUE=''; NC=''
check_environment() { :; }
resolve_config_ref() { echo v9.9.9; }
update_require_signature() { RELEASE_SIGNING_MODE=verified; }
update_refuse_signed_downgrade() { :; }
update_fetch_manifest() { echo FETCHED; }
update_download_manifest_artifacts() {
    printf '%s\\n' '#!/bin/bash' 'echo "NEW_MANAGER $*" > handover.log' > opentranscribe.sh
    echo DOWNLOADED
}
migrate_install_layout() { echo "MIGRATE $*"; }
update_report_env_drift() { :; }
fix_model_cache_permissions() { :; }
apply_deployment_pins() { :; }
get_compose_files() { echo "-f docker-compose.yml"; }
run_upgrade_sequence() { echo "SEQUENCE $*"; echo OLD_MANAGER_RESTARTED; }
update_print_model_cache_note() { :; }
show_access_info() { :; }
"""


def _run_update_full(tmp_path: Path, args: str, version: str = "2.29.1") -> str:
    (tmp_path / "opentranscribe.sh").write_text("# the running manager\n")
    (tmp_path / "docker-compose.yml").write_text("services: {}\n")
    (tmp_path / "release-manifest.txt").write_text("opentranscribe.sh\texec\n")
    bin_dir = _fake_bin(tmp_path, version)
    snippet = (
        _UPDATE_FULL_STUBS
        + _block(MANAGER)
        + '\nmigrate_install_layout() { echo "MIGRATE $*"; }\n'
        + 'LAYOUT_PREVIOUS_MANIFEST="release-manifest.txt.previous"\n'
        + extract_functions(MANAGER, ["update_full_download_and_hand_over", "cmd_update_full"])
        + f"\ncmd_update_full update-full {args}\necho RC:$?\n"
    )
    proc = subprocess.run(
        ["bash", "-c", snippet],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        check=False,
    )
    return proc.stdout + proc.stderr


def test_the_handover_runs_the_new_file(tmp_path: Path):
    out = _run_update_full(tmp_path, "")

    assert "DOWNLOADED" in out, out
    assert (tmp_path / "handover.log").read_text().strip() == "NEW_MANAGER update-full --continue"
    assert "OLD_MANAGER_RESTARTED" not in out, "the old process must not run the restart itself"
    assert (tmp_path / "release-manifest.txt.previous").read_text() == "opentranscribe.sh\texec\n"


def test_continue_migrates_and_restarts_without_downloading(tmp_path: Path):
    out = _run_update_full(tmp_path, "--continue")

    assert "FETCHED" not in out and "DOWNLOADED" not in out, out
    # The move is handed to the shared sequence, which runs it after the #410 refusals.
    assert (
        "SEQUENCE -f docker-compose.yml migrate_install_layout release-manifest.txt "
        "release-manifest.txt.previous layout_stop_stack"
    ) in out, out
    assert "RC:0" in out, out


def test_update_full_with_an_old_compose_stops_before_any_file_changes(tmp_path: Path):
    out = _run_update_full(tmp_path, "", version="2.20.2")

    assert "FETCHED" not in out, out
    assert not (tmp_path / "opentranscribe.sh.bak").exists()
    assert not (tmp_path / "docker-compose.yml.bak").exists()
    assert not (tmp_path / "release-manifest.txt.previous").exists()


def _run_continue_through_the_sequence(tmp_path: Path, preflight_rc: int) -> str:
    """``update-full --continue`` over an old install, with the REAL shared upgrade sequence."""
    install = _old_install(tmp_path)
    bin_dir = _fake_bin(tmp_path)
    snippet = f"""
RED=''; YELLOW=''; GREEN=''; BLUE=''; NC=''
OT_STOP_GRACE_GPU=30
LAYOUT_PREVIOUS_MANIFEST="release-manifest.txt.previous"
check_environment() {{ :; }}
update_report_env_drift() {{ :; }}
fix_model_cache_permissions() {{ :; }}
apply_deployment_pins() {{ :; }}
get_compose_files() {{ echo "-f docker-compose.yml -f {STILL_SHIPPED}"; }}
ensure_engine_secret() {{ :; }}
preflight_upgrade_env() {{ echo PREFLIGHT; return {preflight_rc}; }}
refuse_data_service_downgrade() {{ :; }}
compose_pull_for_upgrade() {{ :; }}
compose_down_for_upgrade() {{ echo UPGRADE_TEARDOWN; }}
perform_phased_restart() {{ :; }}
update_print_model_cache_note() {{ :; }}
show_access_info() {{ :; }}
{_block(MANAGER)}
{extract_functions(MANAGER, ["ot_drain_gpu_workers", "layout_stop_stack"])}
{extract_functions(MANAGER, ["run_upgrade_sequence", "update_full_download_and_hand_over"])}
{extract_function(MANAGER, "cmd_update_full")}
cmd_update_full update-full --continue
echo RC:$?
"""
    proc = subprocess.run(
        ["bash", "-c", snippet],
        capture_output=True,
        text=True,
        cwd=install,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        check=False,
    )
    return proc.stdout + proc.stderr


def test_a_refused_preflight_leaves_the_running_stack_untouched(tmp_path: Path):
    """The #410 gate refuses an upgrade the new backend would reject while the old stack still
    runs. The layout move stops the stack, so it must come after that gate, not before it."""
    out = _run_continue_through_the_sequence(tmp_path, preflight_rc=1)
    install = tmp_path / "install"

    assert "PREFLIGHT" in out and "RC:0" not in out, out
    assert not [c for c in _calls(tmp_path) if " down" in c], _calls(tmp_path)
    for name in REMOVED:
        assert (install / name).exists(), f"{name} moved although the upgrade was refused"
    assert not (install / "backups").exists()


def test_a_passed_preflight_moves_the_layout_before_the_upgrade_teardown(tmp_path: Path):
    """Control for the case above: with the gate passed, the move and its `down` happen."""
    out = _run_continue_through_the_sequence(tmp_path, preflight_rc=0)
    install = tmp_path / "install"

    assert "RC:0" in out, out
    assert out.index("PREFLIGHT") < out.index("UPGRADE_TEARDOWN"), out
    assert [c for c in _calls(tmp_path) if " down" in c], _calls(tmp_path)
    [backup] = _backups(install)
    for name in REMOVED:
        assert (backup / name).exists() and not (install / name).exists()


# --- the wait: readiness, not liveness ----------------------------------------------------------


def _run_phased_restart(tmp_path: Path, *, ready: bool) -> tuple[str, list[str]]:
    urls = tmp_path / "curl.urls"
    body = (
        '{"status":"not_ready","checks":{"postgres":"ok","redis":"ok","schema":"behind head e1f2"}}'
    )
    snippet = f"""
RED=''; YELLOW=''; GREEN=''; BLUE=''; NC=''
STACK_HEALTH_TIMEOUT=10
read_env_value() {{ echo ""; }}
ensure_engine_secret() {{ :; }}
remove_finished_oneshots() {{ :; }}
sleep() {{ :; }}
curl() {{
    local url="${{*: -1}}"
    echo "$url" >> {urls}
    case "$url" in
        */health/ready) {"return 0" if ready else ""}
            case " $* " in *" -sf "*) return 22 ;; esac
            echo '{body}'; return 0 ;;
    esac
    return {0 if ready else 7}
}}
docker() {{ case "$*" in *" ps -a --format "*) echo "running:0" ;; esac; return 0; }}
{extract_function(MANAGER, "perform_phased_restart")}
perform_phased_restart "-f docker-compose.yml"
echo "RC:$?"
"""
    proc = subprocess.run(
        ["bash", "-c", snippet],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
        check=False,
    )
    return proc.stdout + proc.stderr, urls.read_text().splitlines() if urls.exists() else []


def test_the_wait_asks_for_health_ready(tmp_path: Path):
    out, urls = _run_phased_restart(tmp_path, ready=True)

    assert "RC:0" in out, out
    polls = [u for u in urls if "/health" in u]
    assert polls and all(u.endswith("/health/ready") for u in polls), urls


def test_a_backend_that_never_gets_ready_names_the_failing_dependency(tmp_path: Path):
    out, urls = _run_phased_restart(tmp_path, ready=False)

    assert "RC:1" in out, out
    assert "schema: behind head e1f2" in out, out
    assert "postgres: ok" not in out, "only the failing dependencies are named"
