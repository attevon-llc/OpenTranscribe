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


_RULE = (
    "# keep IPv6 off host veths\n"
    'ACTION=="add", SUBSYSTEM=="net", KERNEL=="veth*", '
    'RUN+="/usr/sbin/sysctl -q -w net.ipv6.conf.%k.disable_ipv6=1"\n'
)


def _host(tmp_path: Path, rule: str | None, veths: dict[str, tuple[int, str]]) -> dict[str, Path]:
    """A fake /etc/udev/rules.d, /sys/class/net and /proc/sys/net/ipv6/conf."""
    dirs = {k: tmp_path / k for k in ("rules_dir", "net_dir", "conf_dir")}
    for d in dirs.values():
        d.mkdir()
    (dirs["rules_dir"] / "70-other.rules").write_text("# unrelated\n")
    if rule is not None:
        (dirs["rules_dir"] / "99-veth.rules").write_text(rule)
    for name, (index, disabled) in veths.items():
        (dirs["net_dir"] / name).mkdir()
        (dirs["net_dir"] / name / "ifindex").write_text(f"{index}\n")
        (dirs["conf_dir"] / name).mkdir()
        (dirs["conf_dir"] / name / "disable_ipv6").write_text(f"{disabled}\n")
    return dirs


def test_the_cause_check_passes_only_when_the_rule_reaches_the_newest_veth(tmp_path: Path) -> None:
    """Older veths predate the rule and keep IPv6; the newest one (the stack's own) decides."""
    dirs = _host(tmp_path, _RULE, {"vethold": (8000, "0"), "vethnew": (10651, "1")})
    absent, reason = host_churn.churn_cause_absent(**dirs)
    assert absent and "vethnew" in reason


@pytest.mark.parametrize(
    ("rule", "veths", "why"),
    [
        (None, {"vethnew": (10651, "1")}, "no udev rule"),
        ("# RUN+= disable_ipv6=1 veth, commented out\n", {"vethnew": (2, "1")}, "no udev rule"),
        (_RULE, {"vethold": (9000, "1"), "vethnew": (10651, "0")}, "disable_ipv6=0"),
        (_RULE, {}, "no host veth"),
    ],
)
def test_the_cause_check_fails_without_the_rule_or_its_effect(
    tmp_path: Path, rule: str | None, veths: dict[str, tuple[int, str]], why: str
) -> None:
    absent, reason = host_churn.churn_cause_absent(**_host(tmp_path, rule, veths))
    assert not absent and why in reason


def _point_at(monkeypatch, dirs: dict[str, Path]) -> None:
    """Make ``main`` read the fake host ``dirs`` instead of /etc, /sys and /proc."""
    for attr, key in (
        ("RULES_DIR", "rules_dir"),
        ("NET_DIR", "net_dir"),
        ("IPV6_CONF_DIR", "conf_dir"),
    ):
        monkeypatch.setattr(host_churn, attr, dirs[key])


def test_the_cause_check_falls_through_to_the_churn_check(tmp_path: Path, monkeypatch) -> None:
    """A failed cause check is today's guard: churn still refuses (exit 1)."""
    monkeypatch.setattr(
        host_churn, "container_states", lambda: [_c("op-x", "2099-01-01T00:00:00Z")]
    )
    monkeypatch.setattr(host_churn, "network_states", list)
    argv = ["--exclude-project", "otfresh-x", "--cause-check"]
    for name, (rule, veths, expected) in {
        "without": (None, {}, 1),
        "with": (_RULE, {"vethnew": (5, "1")}, 0),
    }.items():
        (tmp_path / name).mkdir()
        _point_at(monkeypatch, _host(tmp_path / name, rule, veths))
        assert host_churn.main(argv) == expected, name
    assert host_churn.main(argv[:2]) == 1, "without the flag only the symptom is checked"


def _n(name: str, created: str, project: str | None = None) -> dict:
    labels = {"com.docker.compose.project": project} if project else {}
    return {"Name": name, "Created": created, "Labels": labels}


def test_a_network_created_inside_the_window_is_named() -> None:
    """Must fire (D-069): a bridge created 2.5 s before 15 module loads failed in one page.

    Docker gives a new bridge its IPv4 gateway address at create time, and Chromium's address
    tracker counts that as a network change exactly as it counts a veth's IPv6 address. The
    timestamp is the form ``docker network inspect`` prints: local offset and nanoseconds.
    """
    networks = [
        _n("ot-test-minit-net-1a2b", "2026-12-02T04:59:57.851234567-05:00"),
        _n("op-x_default", "2026-12-02T09:59:40.000000001Z", project="op-x"),
    ]
    assert host_churn.network_offenders(networks, "otfresh-rel", 120, NOW) == {
        "ot-test-minit-net-1a2b": 1,
        "op-x": 1,
    }


def test_old_networks_and_the_stack_under_tests_own_are_not_offenders() -> None:
    networks = [
        _n("bridge", "2026-12-01T17:15:51.629542421-05:00"),
        _n("otfresh-rel_default", "2026-12-02T09:59:59Z", project="otfresh-rel"),
        _n("weird", "not a time"),
    ]
    assert host_churn.network_offenders(networks, "otfresh-rel", 120, NOW) == {}


def test_the_cause_check_does_not_excuse_a_new_network(tmp_path: Path, monkeypatch) -> None:
    """The udev rule keeps IPv6 off veths only; a bridge's IPv4 address still reaches the browser."""
    networks = [_n("ot-vp-net", "2099-01-01T00:00:00Z")]
    monkeypatch.setattr(host_churn, "container_states", list)
    monkeypatch.setattr(host_churn, "network_states", lambda: list(networks))
    _point_at(monkeypatch, _host(tmp_path, _RULE, {"vethnew": (5, "1")}))
    argv = ["--exclude-project", "otfresh-x"]
    assert host_churn.main([*argv, "--cause-check"]) == 1
    assert host_churn.main(argv) == 1
    networks.clear()
    assert host_churn.main([*argv, "--cause-check"]) == 0, "a quiet host still passes"


def test_the_guard_asks_for_the_cause_check_only_when_enabled(tmp_path: Path) -> None:
    """The cause check is on by default (M-2 measured zero ERR_NETWORK_CHANGED); =0 turns it off."""
    stub = tmp_path / "python3"
    stub.write_text('#!/bin/sh\necho "args: $*" >&2\nexit 0\n')
    stub.chmod(0o755)
    base = {"PATH": f"{tmp_path}:/usr/bin:/bin", "PROJECT_ROOT": str(REPO_ROOT)}
    script = f'source "{_GUARD}"; refuse_on_host_churn otfresh-x'
    for extra, expected in (({}, True), ({"OT_HOST_CHURN_CAUSE_CHECK": "0"}, False)):
        out = subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            env={**base, **extra},
            timeout=30,
            check=False,
        )
        assert out.returncode == 0
        assert ("--cause-check" in out.stderr) is expected, out.stderr
