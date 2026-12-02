"""scripts/lib/host_churn.py names other projects' containers that started or stopped recently.

Every container start or stop changes the host network, and Chromium then aborts in-flight
requests (net::ERR_NETWORK_CHANGED): two crash-looping containers of another project failed 1-4
random e2e page boots per run (A16). run-e2e.sh refuses to run while this reports anything.
"""

from __future__ import annotations

import datetime
import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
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


def test_run_e2e_refuses_on_churn_before_any_phase() -> None:
    script = (REPO_ROOT / "scripts" / "e2e" / "run-e2e.sh").read_text()
    check = script.index("host_churn.py")
    assert check < script.index("EXIT_NOT_MEASURED=4")
    assert "E2E_ALLOW_HOST_CHURN" in script[check - 600 : check + 900]
