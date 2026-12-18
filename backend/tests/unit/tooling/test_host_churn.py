"""scripts/lib/host_churn.py names other projects' containers that started or stopped recently.

Every container start or stop changes the host network, and Chromium then aborts in-flight
requests (net::ERR_NETWORK_CHANGED): two crash-looping containers of another project failed 1-4
random e2e page boots per run (A16). run-e2e.sh and run-auth-e2e.sh refuse to run while this reports anything.
"""

from __future__ import annotations

import datetime
import importlib.util
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
_spec = importlib.util.spec_from_file_location(
    "host_churn", REPO_ROOT / "scripts" / "lib" / "host_churn.py"
)
assert _spec is not None and _spec.loader is not None
host_churn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(host_churn)

NOW = datetime.datetime(2026, 12, 2, 10, 0, 0, tzinfo=datetime.UTC)
OLD = "2026-12-01T09:00:00.123456789Z"
NEVER = "0001-01-01T00:00:00Z"


def _c(project: str | None, started: str, finished: str = NEVER, name: str = "/c") -> dict:
    labels = {"com.docker.compose.project": project} if project else {}
    return {
        "Name": name,
        "Config": {"Labels": labels},
        "State": {"StartedAt": started, "FinishedAt": finished},
    }


def test_a_crash_looping_container_of_another_project_is_named() -> None:
    """Must fire: started 30 s ago (the op-ch10-research workers restarted every 60 s)."""
    states = [_c("op-ch10-research", "2026-12-02T09:59:30.5Z", "2026-12-02T09:59:33.9Z")]
    assert host_churn.offenders(states, "otfresh-rel", 120, NOW) == {"op-ch10-research": 1}


def test_a_container_stopped_inside_the_window_counts_too() -> None:
    states = [_c("other", OLD, "2026-12-02T09:59:00Z")]
    assert host_churn.offenders(states, "otfresh-rel", 120, NOW) == {"other": 1}


def test_quiet_hosts_and_the_stack_under_test_are_not_offenders() -> None:
    """Must stay clean: long-running containers, and the stack under test's own churn."""
    states = [
        _c("plex", OLD),
        _c("otfresh-rel", "2026-12-02T09:59:50Z"),
        _c(None, OLD, OLD, name="/objective_blackwell"),
    ]
    assert host_churn.offenders(states, "otfresh-rel", 120, NOW) == {}


def test_a_container_without_a_project_is_named_by_its_container_name() -> None:
    states = [_c(None, "2026-12-02T09:59:59Z", name="/testcontainers-ryuk-1")]
    assert host_churn.offenders(states, "otfresh-rel", 120, NOW) == {"testcontainers-ryuk-1": 1}


_GUARD = REPO_ROOT / "scripts" / "lib" / "host-churn-guard.sh"


def _run_guard(tmp_path: Path, churn_rc: int, allow: str | None) -> subprocess.CompletedProcess:
    """Run ``refuse_on_host_churn`` with a stub ``python3`` that reports ``churn_rc``."""
    stub = tmp_path / "python3"
    stub.write_text(
        f"#!/bin/sh\necho 'op-x (3 container(s) started or stopped)'\nexit {churn_rc}\n"
    )
    stub.chmod(0o755)
    env = {"PATH": f"{tmp_path}:/usr/bin:/bin", "PROJECT_ROOT": str(REPO_ROOT)}
    if allow is not None:
        env["E2E_ALLOW_HOST_CHURN"] = allow
    return subprocess.run(
        ["bash", "-c", f'source "{_GUARD}"; refuse_on_host_churn otfresh-x; echo reached'],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )


def test_the_guard_exits_not_measured_on_churn(tmp_path: Path) -> None:
    result = _run_guard(tmp_path, churn_rc=1, allow=None)
    assert result.returncode == 4
    assert "reached" not in result.stdout
    assert "op-x" in result.stderr


def test_the_guard_passes_a_quiet_host_and_an_explicit_override(tmp_path: Path) -> None:
    assert _run_guard(tmp_path, churn_rc=0, allow=None).stdout.strip() == "reached"
    overridden = _run_guard(tmp_path, churn_rc=1, allow="owner said so")
    assert overridden.returncode == 0
    assert "host churn check skipped" in overridden.stderr


def test_the_guard_refuses_when_docker_cannot_be_asked(tmp_path: Path) -> None:
    assert _run_guard(tmp_path, churn_rc=2, allow=None).returncode == 4


@pytest.mark.parametrize(
    ("runner", "first_phase"),
    [
        ("scripts/test/e2e/run-e2e.sh", "EXIT_NOT_MEASURED=4"),
        # The auth runner had no check: its wave-5 LDAP/Keycloak phase ran while another project
        # restarted 23 containers, and the admin login page never booted.
        ("scripts/test/run-auth-e2e.sh", "phase_1_auth_buttons\n"),
    ],
)
def test_every_browser_runner_refuses_on_churn_before_any_phase(
    runner: str, first_phase: str
) -> None:
    script = (REPO_ROOT / runner).read_text()
    assert "lib/host-churn-guard.sh" in script
    call = script.index("refuse_on_host_churn ")
    assert call < script.rindex(first_phase)
