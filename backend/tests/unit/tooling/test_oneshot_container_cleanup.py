"""After a healthy start the managers remove the finished one-shot containers, logs saved first.

Docker Compose has no TTL for a finished ``up`` service, so ``migrate`` and ``minio-init`` stayed
listed as "Exited (0)" after every production start. ``scripts/lib/common.sh``'s
``ot_remove_finished_oneshots`` saves each finished one-shot's log to ``<log dir>/<service>.log``
and then ``docker compose rm -f``s it; a failed or still-running one-shot is kept and reported, and
``OT_KEEP_ONESHOT_CONTAINERS=true`` keeps them all. ``opentranscribe.sh`` runs it only after
``up --wait`` (``start``/``restart``) or ``perform_phased_restart`` (``update``) reported the stack
healthy; ``opentr.sh`` after ``verify_stack_health``. The upgrade rehearsal reads the saved log
instead of the container.

Every behavioural test drives the REAL function bodies against a fake ``docker`` first on ``PATH``
that only records calls and prints canned state; nothing here can reach a Docker daemon.
"""

from __future__ import annotations

import re
import stat
import textwrap
from pathlib import Path

import pytest

from tests.fixtures.env_documented import reference_rows
from tests.unit.support._shell_extract import COMMON
from tests.unit.support._shell_extract import MANAGER
from tests.unit.support._shell_extract import REPO_ROOT
from tests.unit.support._shell_extract import extract_function
from tests.unit.support._shell_extract import extract_functions
from tests.unit.support._shell_extract import requires_install_scripts
from tests.unit.support._shell_extract import run_shell

pytestmark = requires_install_scripts

OPENTR = REPO_ROOT / "opentr.sh"
UPGRADE = REPO_ROOT / "scripts" / "release-tests" / "test-upgrade.sh"
UPDATE_LIB = REPO_ROOT / "scripts" / "release-tests" / "lib" / "update-commands.sh"
CHAIN = "-f docker-compose.yml -f deploy/compose/docker-compose.prod.yml"

# `docker compose config` output: two explicit one-shots, a long-running service, and an overlay
# service with no restart key at all (must never be treated as a one-shot).
CONFIG = textwrap.dedent(
    """\
    name: opentranscribe
    services:
      backend:
        depends_on:
          migrate:
            condition: service_completed_successfully
            restart: true
        restart: always
      lldap:
        image: lldap
      migrate:
        command:
          - sh
        restart: "no"
      minio-init:
        restart: "no"
    networks:
      default:
        name: opentranscribe_default
    """
)


def _fake_docker(tmp_path: Path, states: dict[str, str], *, up_rc: int = 0) -> dict[str, str]:
    """A fake ``docker`` on PATH. ``states`` maps service -> ``State|ExitCode|Name``.

    ``up_rc`` is the exit code of the health-waiting ``up --wait`` only: phase 1 of
    ``perform_phased_restart`` (a plain ``up -d ... backend``) succeeds, so its phase-3 wait is the
    step that fails.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "config.yml").write_text(CONFIG)
    state_file = tmp_path / "states"
    state_file.write_text("".join(f"{svc}={row}\n" for svc, row in states.items()))
    calls = tmp_path / "calls"
    script = bin_dir / "docker"
    script.write_text(
        textwrap.dedent(
            f"""\
            #!/bin/bash
            echo "$*" >> "{calls}"
            [ "$1" = compose ] || exit 0
            shift
            while [ "$1" = -f ]; do shift 2; done
            last="${{!#}}"
            case "$1" in
              config) cat "{tmp_path}/config.yml" ;;
              up) case "$*" in *" --wait "*) exit {up_rc} ;; esac ;;
              ps) grep "^${{last}}=" "{state_file}" | cut -d= -f2- ;;
              logs) echo "LOG-OF-${{last}}" ;;
            esac
            exit 0
            """
        )
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path)}


def _calls(tmp_path: Path) -> list[str]:
    path = tmp_path / "calls"
    return path.read_text().splitlines() if path.exists() else []


def _rm_calls(tmp_path: Path) -> list[str]:
    return [c for c in _calls(tmp_path) if re.search(r"^compose .* rm -f ", c)]


def _cleanup_snippet(log_dir: str = "logs") -> str:
    return f"""
{extract_functions(COMMON, ["read_env_value", "ot_oneshot_services", "ot_remove_finished_oneshots"])}
ot_remove_finished_oneshots "{CHAIN}" {log_dir}
echo "RC:$?"
"""


HEALTHY = {
    "migrate": "exited|0|opentranscribe-migrate",
    "minio-init": "exited|0|opentranscribe-minio-init-1",
    "backend": "running|0|opentranscribe-backend",
    "lldap": "exited|0|opentranscribe-lldap",
}


def test_a_healthy_start_removes_both_finished_oneshots_and_saves_their_logs_first(tmp_path: Path):
    env = _fake_docker(tmp_path, HEALTHY)
    out = run_shell(_cleanup_snippet(), env=env, cwd=tmp_path)

    assert "RC:0" in out, out
    assert _rm_calls(tmp_path) == [
        f"compose {CHAIN} rm -f migrate",
        f"compose {CHAIN} rm -f minio-init",
    ]
    calls = _calls(tmp_path)
    for svc, container in (
        ("migrate", "opentranscribe-migrate"),
        ("minio-init", "opentranscribe-minio-init-1"),
    ):
        logs_at = calls.index(f"compose {CHAIN} logs --no-color --timestamps {svc}")
        assert logs_at < calls.index(f"compose {CHAIN} rm -f {svc}"), calls
        saved = (tmp_path / "logs" / f"{svc}.log").read_text()
        assert re.match(
            rf"^===== \d{{4}}-\d\d-\d\dT[\d:]+Z \| {svc} \| container {container} \| exit 0 ", saved
        )
        assert f"LOG-OF-{svc}" in saved
    assert not [c for c in calls if "lldap" in c or c.endswith(" backend")], (
        "only explicit one-shots"
    )


def test_a_second_start_appends_to_the_saved_log(tmp_path: Path):
    env = _fake_docker(tmp_path, HEALTHY)
    run_shell(_cleanup_snippet(), env=env, cwd=tmp_path)
    run_shell(_cleanup_snippet(), env=env, cwd=tmp_path)
    assert (tmp_path / "logs" / "migrate.log").read_text().count("LOG-OF-migrate") == 2


def test_a_failed_oneshot_is_kept_and_reported(tmp_path: Path):
    env = _fake_docker(tmp_path, {**HEALTHY, "migrate": "exited|3|opentranscribe-migrate"})
    out = run_shell(_cleanup_snippet(), env=env, cwd=tmp_path)

    assert "Kept one-shot 'migrate': it exited 3" in out, out
    assert _rm_calls(tmp_path) == [f"compose {CHAIN} rm -f minio-init"]
    assert not (tmp_path / "logs" / "migrate.log").exists()


def test_a_still_running_oneshot_is_kept(tmp_path: Path):
    env = _fake_docker(tmp_path, {**HEALTHY, "minio-init": "running|0|opentranscribe-minio-init-1"})
    out = run_shell(_cleanup_snippet(), env=env, cwd=tmp_path)

    assert "Kept one-shot 'minio-init': it is still running" in out, out
    assert _rm_calls(tmp_path) == [f"compose {CHAIN} rm -f migrate"]


@pytest.mark.parametrize("via", ["environment", ".env"])
def test_the_opt_out_keeps_them(tmp_path: Path, via: str):
    env = _fake_docker(tmp_path, HEALTHY)
    if via == "environment":
        env["OT_KEEP_ONESHOT_CONTAINERS"] = "true"
    else:
        (tmp_path / ".env").write_text("OT_KEEP_ONESHOT_CONTAINERS=true\n")
    out = run_shell(_cleanup_snippet(), env=env, cwd=tmp_path)

    assert "Keeping finished one-shot containers" in out, out
    assert _rm_calls(tmp_path) == []
    assert not (tmp_path / "logs").exists()


def _manager_constant(name: str) -> str:
    match = re.search(rf"^{name}=\d+$", MANAGER.read_text(), re.M)
    assert match, f"{name} not set in opentranscribe.sh"
    return match.group(0)


def _manager_snippet(entry: str) -> str:
    return f"""
RED=''; YELLOW=''; GREEN=''; BLUE=''; NC=''
{extract_functions(COMMON, ["read_env_value", "ot_oneshot_services", "ot_remove_finished_oneshots"])}
{_manager_constant("STACK_HEALTH_TIMEOUT")}
ensure_engine_secret() {{ :; }}
curl() {{ return 0; }}
sleep() {{ :; }}
{extract_functions(MANAGER, ["up_wait_and_tidy", "remove_finished_oneshots", "perform_phased_restart"])}
{entry} "{CHAIN}"
echo "RC:$?"
"""


@pytest.mark.parametrize("entry", ["up_wait_and_tidy", "perform_phased_restart"])
def test_the_manager_cleans_up_only_after_the_stack_became_healthy(tmp_path: Path, entry: str):
    env = _fake_docker(tmp_path, HEALTHY)
    out = run_shell(_manager_snippet(entry), env=env, cwd=tmp_path)

    assert "RC:0" in out, out
    assert f"compose {CHAIN} up -d --wait --wait-timeout 900" in _calls(tmp_path)
    assert len(_rm_calls(tmp_path)) == 2, _calls(tmp_path)


@pytest.mark.parametrize("entry", ["up_wait_and_tidy", "perform_phased_restart"])
def test_the_manager_never_cleans_up_a_stack_that_did_not_become_healthy(
    tmp_path: Path, entry: str
):
    env = _fake_docker(tmp_path, HEALTHY, up_rc=1)
    out = run_shell(_manager_snippet(entry), env=env, cwd=tmp_path)

    assert "RC:1" in out, out
    assert _rm_calls(tmp_path) == []
    assert not [c for c in _calls(tmp_path) if " logs --no-color " in c]


@pytest.mark.parametrize("command", ["cmd_start", "cmd_restart"])
def test_start_and_restart_go_through_the_health_gated_bringup(command: str):
    body = extract_function(MANAGER, command)
    assert 'up_wait_and_tidy "$compose_files" || exit 1' in body
    assert not re.search(r"^\s*docker compose .* up -d\s*$", body, re.M), body


_DEV_CALL = re.compile(r"^\s+ot_remove_finished_oneshots \"\$COMPOSE_FILES\" .*$", re.M)


@pytest.mark.parametrize("function", ["start_app", "reset_and_init"])
def test_the_dev_manager_cleans_up_after_its_health_check(function: str):
    body = extract_function(OPENTR, function)
    health = body.index('verify_stack_health "$COMPOSE_FILES"')
    call = _DEV_CALL.search(body, health)
    assert call is not None, body
    assert call.group(0).strip() == (
        'ot_remove_finished_oneshots "$COMPOSE_FILES" "logs/${COMPOSE_PROJECT_NAME:-opentranscribe}"'
    )


def test_the_dev_manager_keeps_one_log_directory_per_compose_project(tmp_path: Path):
    call = _DEV_CALL.search(extract_function(OPENTR, "start_app"))
    assert call is not None
    env = {**_fake_docker(tmp_path, HEALTHY), "COMPOSE_PROJECT_NAME": "otfresh-x"}
    snippet = f"""
{extract_functions(COMMON, ["read_env_value", "ot_oneshot_services", "ot_remove_finished_oneshots"])}
COMPOSE_FILES="{CHAIN}"
{call.group(0)}
"""
    run_shell(snippet, env=env, cwd=tmp_path)
    assert "LOG-OF-migrate" in (tmp_path / "logs" / "otfresh-x" / "migrate.log").read_text()


def test_the_upgrade_rehearsal_reads_the_saved_migrate_log(tmp_path: Path):
    install = tmp_path / "after"
    (install / "logs").mkdir(parents=True)
    (install / "logs" / "migrate.log").write_text("===== header\nINFO alembic upgrade a -> b\n")
    out_file = tmp_path / "migration-log.txt"
    snippet = f"""
{extract_function(UPDATE_LIB, "uc_capture_migration_log")}
uc_capture_migration_log "{install}" "{out_file}"; echo "RC:$?"
uc_capture_migration_log "{tmp_path / "nowhere"}" "{tmp_path / "other.txt"}"; echo "RC:$?"
"""
    out = run_shell(snippet)
    assert out.splitlines() == ["RC:0", "RC:1"], out
    assert "alembic upgrade a -> b" in out_file.read_text()

    phase = extract_function(UPGRADE, "phase_08_start_new")
    capture = phase.index('uc_capture_migration_log "$stage_after" "$TEST_ROOT/migration-log.txt"')
    assert "migration-log.txt" not in phase[:capture], "nothing else may write the excerpt"
    assert phase.index("_init_report") < phase.index('uc_assert_oneshot_tidy "$stage_after"')


@pytest.mark.parametrize(
    ("saved", "ps_out", "ps_rc", "expected"),
    [
        (True, "", 0, ["PASS|update saved", "PASS|update removed"]),
        (False, "", 0, ["FAIL|update saved", "PASS|update removed"]),
        (True, "abc123", 0, ["PASS|update saved", "FAIL|update removed"]),
        (True, "", 1, ["PASS|update saved", "FAIL|update removed"]),
    ],
)
def test_the_upgrade_rehearsal_records_the_tidy_up(
    tmp_path: Path, saved: bool, ps_out: str, ps_rc: int, expected: list[str]
):
    install = tmp_path / "after"
    (install / "logs").mkdir(parents=True)
    if saved:
        (install / "logs" / "migrate.log").write_text("LOG\n")
    snippet = f"""
source "{UPGRADE.parent / "lib" / "assertions.sh"}"
as_record() {{ echo "$1|$2"; }}
docker() {{ echo "ARGS $*" >&2; [ -n "{ps_out}" ] && echo "{ps_out}"; return {ps_rc}; }}
GR_SCENARIO_PROJECT=ot-reltest-x
{extract_function(UPDATE_LIB, "uc_assert_oneshot_tidy")}
uc_assert_oneshot_tidy "{install}"
"""
    out = run_shell(snippet)
    rows = [line for line in out.splitlines() if "|" in line and not line.startswith("ARGS")]
    assert [row[: len(want)] for row, want in zip(rows, expected, strict=True)] == expected, out
    assert "label=com.docker.compose.project=ot-reltest-x" in out, out
    assert "label=com.docker.compose.service=migrate" in out, out


def test_the_opt_out_is_documented_in_env_example():
    """The opt-out has a row on the generated env reference page, read by the managers' scripts
    (plan 04 ENV-3 moved it out of the short ``.env.example``)."""
    rows = reference_rows()
    assert "OT_KEEP_ONESHOT_CONTAINERS" in rows
    assert "scripts" in rows["OT_KEEP_ONESHOT_CONTAINERS"]
