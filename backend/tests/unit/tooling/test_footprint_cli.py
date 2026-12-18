"""Both CLIs select the footprint the same way (plan 05, FP-4 step 2; contracts C2, C11).

``opentranscribe.sh`` (installs) and ``opentr.sh`` (developers) read ``OT_FOOTPRINT`` (the
shell, then ``.env``; empty means ``standard``), export the row through
``scripts/lib/footprint.sh`` and append the home overlay after every other overlay. An install
with no ``OT_FOOTPRINT`` resolves the chain it resolved before FP-4, file for file: the expected
chains below were read from both CLIs at 526b75ea0, before the first edit. A combination the home
layout cannot run with exits 2 before anything starts.

Each case runs the real scripts in a scratch copy of the tree, with ``docker`` and
``nvidia-smi`` stubbed on ``PATH`` the way ``test_manager_layout_migration.py`` stubs them.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.fixtures.compose_tree import copy_compose_files

REPO_ROOT = Path(__file__).resolve().parents[4]
HOME = "deploy/compose/docker-compose.home.yml"

BASE = "docker-compose.yml"
PROD = "deploy/compose/docker-compose.prod.yml"
GPU = "deploy/compose/docker-compose.gpu.yml"
ENGINE_GPU = "deploy/compose/docker-compose.engine-gpu.yml"
LITE = "deploy/compose/docker-compose.lite.yml"
DEMO = "deploy/compose/docker-compose.demo.yml"
DB_ROLES = "deploy/compose/docker-compose.db-roles.yml"
BACKUP = "deploy/compose/docker-compose.backup.yml"
DEV = "deploy/compose/dev/docker-compose.dev.yml"


def tree(tmp_path: Path, *, nvidia: bool = True) -> tuple[Path, dict[str, str]]:
    """A scratch install with both CLIs, the compose files, the footprint table and stubs."""
    root = tmp_path / "install"
    root.mkdir()
    copy_compose_files(REPO_ROOT, root)
    for name in ("opentranscribe.sh", "opentr.sh", "release-manifest.txt"):
        shutil.copy(REPO_ROOT / name, root / name)
    (root / "deploy").mkdir(exist_ok=True)
    shutil.copy(REPO_ROOT / "deploy" / "footprints.tsv", root / "deploy" / "footprints.tsv")
    for folder in ("lib", "cli"):
        shutil.copytree(
            REPO_ROOT / "scripts" / folder,
            root / "scripts" / folder,
            ignore=shutil.ignore_patterns("__pycache__", "*.py", "*.md"),
        )
    stubs = tmp_path / "bin"
    stubs.mkdir()
    info = 'echo "Runtimes: runc nvidia"' if nvidia else ":"
    for tool, body in (
        (
            "docker",
            f'echo "$*" >> "{tmp_path}/docker.calls"\n'
            'case "$*" in\n'
            f"  info*) {info} ;;\n"
            '  "compose version --short") echo 2.29.1 ;;\n'
            "esac",
        ),
        ("nvidia-smi", 'echo "8.6"'),
    ):
        (stubs / tool).write_text(f"#!/bin/bash\n{body}\nexit 0\n", encoding="utf-8")
        (stubs / tool).chmod(0o755)
    probe = tmp_path / "probe"
    probe.write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
    probe.chmod(0o755)
    env = {
        "PATH": f"{stubs}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "OPENTR_NO_ENV_LINK": "1",
        "OT_PORT_PROBE": str(probe),
    }
    return root, env


def write_env(root: Path, lines: list[str]) -> None:
    (root / ".env").write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")


def manager(root: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "opentranscribe.sh", *args],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def opentr(root: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "opentr.sh", *args],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def manager_chain(root: Path, env: dict[str, str]) -> list[str]:
    proc = manager(root, env, "compose-files")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return [word for word in proc.stdout.split() if word != "-f"]


def opentr_chain(root: Path, env: dict[str, str], mode: str, *flags: str) -> list[str]:
    proc = opentr(root, env, "start", mode, "--gpu-device", "1", *flags, "--dry-run")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return re.findall(r"^\s+- (\S+\.yml)$", proc.stdout, re.MULTILINE)


# .env -> the chain each CLI resolved at 526b75ea0, before FP-4's first edit.
TODAY = {
    "plain": (
        ["REDIS_PASSWORD=x"],
        [BASE, PROD, GPU, ENGINE_GPU],
        [BASE, DEV, GPU, ENGINE_GPU],
        [BASE, PROD, GPU, ENGINE_GPU],
    ),
    "lite": (
        ["DEPLOYMENT_MODE=lite"],
        [BASE, PROD, LITE],
        [BASE, DEV, GPU, ENGINE_GPU],
        [BASE, PROD, GPU, ENGINE_GPU],
    ),
    "demo": (
        ["DEMO_MODE=true"],
        [BASE, PROD, GPU, ENGINE_GPU, DEMO],
        [BASE, DEV, GPU, ENGINE_GPU],
        [BASE, PROD, GPU, ENGINE_GPU],
    ),
    "backup-db-roles": (
        ["BACKUP_OVERLAY_ENABLED=true", "POSTGRES_APP_USER=app"],
        [BASE, PROD, GPU, ENGINE_GPU, DB_ROLES, BACKUP],
        [BASE, DEV, GPU, DB_ROLES, ENGINE_GPU],
        [BASE, PROD, GPU, DB_ROLES, ENGINE_GPU],
    ),
}


@pytest.mark.parametrize("case", sorted(TODAY))
def test_no_footprint_resolves_todays_chain(tmp_path: Path, case: str) -> None:
    lines, want_manager, want_dev, want_prod = TODAY[case]
    root, env = tree(tmp_path)
    write_env(root, lines)

    assert manager_chain(root, env) == want_manager
    assert opentr_chain(root, env, "dev") == want_dev
    assert opentr_chain(root, env, "prod") == want_prod


# The chains with a footprint set: the home overlay after every other overlay, nothing else.
@pytest.mark.parametrize("case", ["plain", "backup-db-roles"])
@pytest.mark.parametrize("footprint", ["tiny", "small"])
def test_both_clis_print_the_same_chain_for_one_env(
    tmp_path: Path, case: str, footprint: str
) -> None:
    lines, want_manager, want_dev, want_prod = TODAY[case]
    root, env = tree(tmp_path)
    write_env(root, [*lines, f"OT_FOOTPRINT={footprint}"])

    chains = {
        "manager": manager_chain(root, env),
        "dev": opentr_chain(root, env, "dev"),
        "prod": opentr_chain(root, env, "prod"),
    }

    assert chains == {
        "manager": [*want_manager, HOME],
        "dev": [*want_dev, HOME],
        "prod": [*want_prod, HOME],
    }


def test_standard_by_name_is_the_chain_with_no_footprint(tmp_path: Path) -> None:
    lines, want_manager, want_dev, _ = TODAY["plain"]
    root, env = tree(tmp_path)
    write_env(root, [*lines, "OT_FOOTPRINT=standard"])

    assert manager_chain(root, env) == want_manager
    assert opentr_chain(root, env, "dev") == want_dev


def test_the_shell_wins_over_env_for_the_manager(tmp_path: Path) -> None:
    root, env = tree(tmp_path)
    write_env(root, ["OT_FOOTPRINT=small"])

    assert HOME not in manager_chain(root, {**env, "OT_FOOTPRINT": "standard"})


def test_bare_compose_calls_of_opentr_see_the_home_overlay(tmp_path: Path) -> None:
    """status, logs and restart-* run bare `docker compose`, which reads COMPOSE_FILE."""
    root, env = tree(tmp_path)
    write_env(root, ["OT_FOOTPRINT=small"])
    (root / "scripts" / "cli" / "opentr-dispatch.sh").write_text(
        'opentr_dispatch() { echo "COMPOSE_FILE=$COMPOSE_FILE"; }\n', encoding="utf-8"
    )

    proc = opentr(root, env, "status")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.strip().endswith(f":{HOME}"), proc.stdout


@pytest.mark.parametrize(
    ("lines", "reason"),
    [
        (["OT_FOOTPRINT=small", "DEMO_MODE=true"], "DEMO_MODE=true"),
        (["OT_FOOTPRINT=nosuch"], "unknown footprint 'nosuch'"),
    ],
)
def test_a_refused_combination_exits_2_in_the_manager(
    tmp_path: Path, lines: list[str], reason: str
) -> None:
    root, env = tree(tmp_path)
    write_env(root, lines)

    for command in ("compose-files", "stop", "status", "logs"):
        proc = manager(root, env, command)
        assert proc.returncode == 2, (command, proc.stdout + proc.stderr)
        assert reason in proc.stderr, proc.stderr
    log = tmp_path / "docker.calls"
    calls = log.read_text().splitlines() if log.exists() else []
    assert not [c for c in calls if c.startswith("compose")], calls


@pytest.mark.parametrize(
    ("flags", "reason"),
    [(("--gpu-scale",), "--gpu-scale"), (("--with-mock-llm",), "celery-nlp-worker")],
)
def test_a_refused_combination_exits_2_in_opentr(
    tmp_path: Path, flags: tuple[str, ...], reason: str
) -> None:
    root, env = tree(tmp_path)
    write_env(root, ["OT_FOOTPRINT=tiny"])

    proc = opentr(root, env, "start", "dev", "--gpu-device", "1", *flags, "--dry-run")

    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert reason in proc.stderr
    assert "DRY RUN" not in proc.stdout


def test_the_same_flags_start_without_a_footprint(tmp_path: Path) -> None:
    """Control for the case above: the refusal comes from the footprint, not the flag."""
    root, env = tree(tmp_path)
    write_env(root, ["REDIS_PASSWORD=x"])

    assert "deploy/compose/dev/docker-compose.mock-llm.yml" in opentr_chain(
        root, env, "dev", "--with-mock-llm"
    )


# --- footprint: show and set --------------------------------------------------------------------


def _curl_stub(tmp_path: Path, page: str | None) -> None:
    """``curl`` answering the queue gauges with ``page``, or failing as an unreachable API."""
    curl = tmp_path / "bin" / "curl"
    if page is None:
        curl.write_text("#!/bin/bash\nexit 7\n", encoding="utf-8")
    else:
        (tmp_path / "page.txt").write_text(page, encoding="utf-8")
        curl.write_text(f'#!/bin/bash\ncat "{tmp_path}/page.txt"\n', encoding="utf-8")
    curl.chmod(0o755)


IDLE = 'celery_queue_depth{queue="cpu"} 0.0\ncelery_queue_reserved{queue="cpu"} 0.0\n'
BUSY = 'celery_queue_depth{queue="cpu"} 0.0\ncelery_queue_reserved{queue="gpu"} 1.0\n'


@pytest.mark.parametrize("cli", [manager, opentr])
def test_footprint_prints_the_active_row(tmp_path: Path, cli) -> None:
    root, env = tree(tmp_path)
    write_env(root, ["OT_FOOTPRINT=tiny"])

    proc = cli(root, env, "footprint")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "Footprint: tiny (OT_FOOTPRINT)" in proc.stdout
    assert re.search(r"search_heap\s+1g", proc.stdout), proc.stdout
    assert re.search(r"min_ram_gb\s+unmeasured", proc.stdout), proc.stdout


@pytest.mark.parametrize(("page", "why"), [(None, "did not answer"), (BUSY, "queued or running")])
@pytest.mark.parametrize("cli", [manager, opentr])
def test_footprint_set_refuses_while_busy_or_unanswered(
    tmp_path: Path, cli, page: str | None, why: str
) -> None:
    root, env = tree(tmp_path)
    write_env(root, ["REDIS_PASSWORD=x"])
    before = (root / ".env").read_bytes()
    _curl_stub(tmp_path, page)

    proc = cli(root, env, "footprint", "set", "small")

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert why in proc.stderr
    assert (root / ".env").read_bytes() == before
    assert not (root / "backups").exists()


def test_footprint_set_backs_up_rewrites_one_line_and_restarts(tmp_path: Path) -> None:
    root, env = tree(tmp_path)
    write_env(root, ["REDIS_PASSWORD=x", "OT_FOOTPRINT=standard", "B=2"])
    before = (root / ".env").read_text()
    _curl_stub(tmp_path, IDLE)

    proc = manager(root, env, "footprint", "set", "small")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (root / ".env").read_text() == "REDIS_PASSWORD=x\nOT_FOOTPRINT=small\nB=2\n"
    [backup] = (root / "backups").glob("env-before-footprint-*")
    assert backup.read_text() == before
    calls = (tmp_path / "docker.calls").read_text()
    assert f"-f {HOME} down" in calls, calls
    assert f"-f {HOME} up" in calls, calls


def test_footprint_set_refuses_an_unknown_name(tmp_path: Path) -> None:
    root, env = tree(tmp_path)
    write_env(root, ["REDIS_PASSWORD=x"])
    _curl_stub(tmp_path, IDLE)

    proc = manager(root, env, "footprint", "set", "huge")

    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "unknown footprint 'huge'" in proc.stderr
    assert "OT_FOOTPRINT" not in (root / ".env").read_text()


# --- the installer: --footprint and auto ---------------------------------------------------------

INSTALLER = REPO_ROOT / "setup-opentranscribe.sh"
TEMPLATE = "REDIS_PASSWORD=x\nOPENSEARCH_JAVA_OPTS=-Xms4g -Xmx4g\n"
MEASURED = (
    "footprint\tlayout\tcpu_worker_concurrency\tio_worker_concurrency\tsearch_heap\t"
    "engine_gpu_profile\tengine_cpu_profile\tflower\tdocs\tmin_ram_gb\tmin_vram_gb\tevidence\n"
    "tiny\thome\t2\t4\t1g\t-\t-\t0\t0\t1\t0\trun\n"
    "small\thome\t4\t8\t2g\t-\t-\t1\t1\t2\t12\trun\n"
    "standard\tsplit\t-\t-\t-\t-\t-\t1\t1\t999999\t12\trun\n"
)


def install(
    tmp_path: Path,
    *,
    fresh: bool,
    footprint: str = "",
    table: str | None = None,
    vram_mib: int = 24576,
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run the installer's own ``_write_footprint_setting`` over a downloaded tree."""
    from tests.unit.support._shell_extract import extract_functions

    root, env = tree(tmp_path)
    (root / ".env").write_text(TEMPLATE, encoding="utf-8")
    smi = tmp_path / "bin" / "nvidia-smi"
    smi.write_text(f"#!/bin/bash\necho {vram_mib}\n", encoding="utf-8")
    if table is not None:
        (root / "deploy" / "footprints.tsv").write_text(table, encoding="utf-8")
    snippet = (
        "set -euo pipefail\nRED=''; GREEN=''; YELLOW=''; BLUE=''; NC=''\n"
        'print_success() { echo "OK $*"; }\nprint_error() { echo "ERR $*" >&2; }\n'
        f'_FRESH_INSTALL="{"true" if fresh else "false"}"\nFOOTPRINT="{footprint}"\n'
        'FORCE_CPU="false"\n'
        + extract_functions(
            INSTALLER,
            [
                "cpu_forced",
                "_sed_env_inplace",
                "_replace_env_value",
                "_append_env_line",
                "_upsert_env",
                "_write_footprint_setting",
            ],
        )
        + "\n_write_footprint_setting\n"
    )
    proc = subprocess.run(
        ["bash", "-c", snippet],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return proc, root / ".env"


def test_auto_on_an_upgrade_writes_nothing(tmp_path: Path) -> None:
    proc, env_file = install(tmp_path, fresh=False, table=MEASURED)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert env_file.read_text() == TEMPLATE


def test_an_explicit_footprint_on_an_upgrade_writes_nothing_and_says_how(tmp_path: Path) -> None:
    proc, env_file = install(tmp_path, fresh=False, footprint="small")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert env_file.read_text() == TEMPLATE
    assert "footprint set small" in proc.stdout


def test_auto_never_picks_on_an_unmeasured_need(tmp_path: Path) -> None:
    """The shipped table says `unmeasured` for min_ram_gb: auto falls back to standard and says so."""
    proc, env_file = install(tmp_path, fresh=True)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "OT_FOOTPRINT=standard\n" in env_file.read_text()
    assert "not measured yet: standard small tiny" in proc.stderr, proc.stderr
    assert "OPENSEARCH_JAVA_OPTS=-Xms4g" in env_file.read_text(), "standard keeps the template heap"


def test_auto_picks_the_largest_measured_footprint_the_host_meets(tmp_path: Path) -> None:
    proc, env_file = install(tmp_path, fresh=True, table=MEASURED, vram_mib=24576)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    text = env_file.read_text()
    assert "OT_FOOTPRINT=small\n" in text
    assert "\nOPENSEARCH_JAVA_OPTS=" not in "\n" + text, "the row's heap must apply"
    assert "footprint auto: small" in proc.stderr


def test_auto_without_gpu_memory_picks_tiny(tmp_path: Path) -> None:
    proc, env_file = install(tmp_path, fresh=True, table=MEASURED, vram_mib=0)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "OT_FOOTPRINT=tiny\n" in env_file.read_text()


def test_an_explicit_footprint_on_a_fresh_install_is_written(tmp_path: Path) -> None:
    proc, env_file = install(tmp_path, fresh=True, footprint="tiny")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "OT_FOOTPRINT=tiny\n" in env_file.read_text()


def test_an_unknown_footprint_stops_the_install(tmp_path: Path) -> None:
    proc, env_file = install(tmp_path, fresh=True, footprint="huge")

    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "unknown footprint 'huge'" in proc.stderr
    assert "OT_FOOTPRINT" not in env_file.read_text()


def test_the_installer_embeds_no_copy_of_the_table() -> None:
    text = INSTALLER.read_text(encoding="utf-8")
    assert "min_ram_gb\tmin_vram_gb" not in text
    assert "\ntiny\thome" not in text


@pytest.mark.parametrize(("args", "rc"), [("--footprint ../x", 2), ("--footprint", 2)])
def test_the_flag_parser_rejects_a_bad_value(args: str, rc: int) -> None:
    from tests.unit.support._shell_extract import extract_functions

    snippet = (
        "RED=''; NC=''\n"
        + extract_functions(INSTALLER, ["require_flag_value", "parse_installer_args"])
        + f'\nparse_installer_args {args}\necho "FOOTPRINT=$FOOTPRINT"\n'
    )
    proc = subprocess.run(
        ["bash", "-c", snippet], capture_output=True, text=True, timeout=60, check=False
    )

    assert proc.returncode == rc, proc.stdout + proc.stderr
    assert "FOOTPRINT=" not in proc.stdout


def test_the_flag_parser_takes_a_name() -> None:
    from tests.unit.support._shell_extract import extract_functions

    snippet = (
        "RED=''; NC=''\n"
        + extract_functions(INSTALLER, ["require_flag_value", "parse_installer_args"])
        + '\nparse_installer_args --footprint tiny --cpu\necho "FOOTPRINT=$FOOTPRINT"\n'
    )
    proc = subprocess.run(
        ["bash", "-c", snippet], capture_output=True, text=True, timeout=60, check=False
    )

    assert proc.stdout.strip() == "FOOTPRINT=tiny", proc.stdout + proc.stderr


# --- restart and logs on a home footprint (FP-4 step 6) ------------------------------------------


def test_the_shell_wins_over_env_for_opentr(tmp_path: Path) -> None:
    root, env = tree(tmp_path)
    write_env(root, ["OT_FOOTPRINT=small"])

    assert HOME not in opentr_chain(root, {**env, "OT_FOOTPRINT": "standard"}, "dev")


@pytest.mark.parametrize(
    ("footprint", "skipped"),
    [
        ("tiny", {"celery-nlp-worker", "celery-redaction", "celery-cloud-asr-worker", "flower"}),
        ("small", {"celery-nlp-worker", "celery-redaction", "celery-cloud-asr-worker"}),
        ("", set()),
    ],
)
def test_restart_backend_skips_services_at_zero_replicas(
    tmp_path: Path, footprint: str, skipped: set[str]
) -> None:
    root, env = tree(tmp_path)
    write_env(root, [f"OT_FOOTPRINT={footprint}"] if footprint else ["REDIS_PASSWORD=x"])

    proc = opentr(root, env, "restart-backend")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    calls = (tmp_path / "docker.calls").read_text().splitlines()
    [restart] = [c for c in calls if c.startswith("compose restart") and "backend" in c]
    restarted = set(restart.split())
    assert "celery-cpu-worker" in restarted and "celery-download-worker" in restarted
    assert not skipped & restarted, restart
    if not skipped:
        assert {"celery-nlp-worker", "flower"} <= restarted


@pytest.mark.parametrize("cli", [manager, opentr])
def test_logs_of_an_absorbed_worker_names_the_one_that_runs_its_queues(tmp_path: Path, cli) -> None:
    root, env = tree(tmp_path)
    write_env(root, ["OT_FOOTPRINT=small"])

    proc = cli(root, env, "logs", "celery-cloud-asr-worker")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "its queues run in celery-download-worker" in proc.stdout
    log = tmp_path / "docker.calls"
    assert "logs" not in (log.read_text() if log.exists() else "")


def test_logs_of_a_worker_on_the_standard_layout_are_shown(tmp_path: Path) -> None:
    root, env = tree(tmp_path)
    write_env(root, ["REDIS_PASSWORD=x"])

    proc = opentr(root, env, "logs", "celery-nlp-worker")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "its queues run in" not in proc.stdout
    assert "logs -f celery-nlp-worker" in (tmp_path / "docker.calls").read_text()
