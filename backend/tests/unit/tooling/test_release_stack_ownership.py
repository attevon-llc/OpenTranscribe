"""A rehearsal removes the stacks it started on every exit, and the next run removes a killed one's.

Rehearsal of 2026-12-10: a logout killed the rehearsal in Scenario B. The interrupt teardown was
cut off by the logout's second signal (containers stopped, never removed) and by design left the
volumes; the only ownership record was a host-wide stamp the next run's first cleanup deleted. The
next run then refused every scenario and a person removed 20 containers and 11 volumes by hand.

These tests run the real ``lib/guardrails.sh`` (and ``lib/stack-ownership.sh``) against a stateful
fake ``docker`` on PATH and a real ``flock``: the claim and liveness are the kernel's, not a stub's.
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.unit.tooling._fake_docker_daemon import BASH as _BASH
from tests.unit.tooling._fake_docker_daemon import GUARDRAILS as _GUARDRAILS
from tests.unit.tooling._fake_docker_daemon import REPO as _REPO
from tests.unit.tooling._fake_docker_daemon import UPGRADE_LEFTOVER
from tests.unit.tooling._fake_docker_daemon import Host
from tests.unit.tooling._fake_docker_daemon import merge
from tests.unit.tooling._fake_docker_daemon import stack

_REAP = _REPO / "scripts" / "release-tests" / "reap-abandoned-stacks.sh"
_REHEARSE = _REPO / "scripts" / "release" / "65-rehearse.sh"

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(shutil.which("flock") is None, reason="needs util-linux flock"),
]


def _preflight(host: Host, scenario: str = "fresh-install", **extra: str):
    return host.run(host.scenario_script(scenario, "gr_preflight; echo PREFLIGHT_OK"), **extra)


# ── (a) a killed rehearsal run removes the stack it started ─────────────────────────────────


def _start_then_kill(host: Host, sig: int, *, second: int | None = None) -> str:
    """Run preflight, simulate `up` (the stack appears in the daemon), then deliver SIG."""
    up = host.tmp / "up.json"
    up.write_text(json.dumps(UPGRADE_LEFTOVER), encoding="utf-8")
    merge = (
        "import json,sys; p=sys.argv[1]; s=json.load(open(p)); u=json.load(open(sys.argv[2]));"
        " [s[k].update(u[k]) for k in s]; json.dump(s, open(p, 'w'))"
    )
    body = f"""
gr_preflight
{sys.executable} -c "{merge}" "$FAKE_DOCKER_STATE" "{up}"
sleep 20 >/dev/null 2>&1 &
echo "UP_DONE sleeper=$!"
wait
"""
    proc = subprocess.Popen(  # fixed argv: bash running the repo's guardrails
        [_BASH, "-c", host.scenario_script("upgrade", body)],
        env=host.env(OT_RELEASE_TEST_TEARDOWN_ON_EXIT="1", FAKE_DOCKER_STOP_DELAY="1"),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert proc.stdout is not None
    lines: list[str] = []
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        line = proc.stdout.readline()
        if not line:
            break
        lines.append(line)
        if "UP_DONE" in line:
            break
    assert any("UP_DONE" in ln for ln in lines), "".join(lines)
    proc.send_signal(sig)
    if second is not None:
        # Mid-teardown: the fake logs `stop` and then takes 1 s to return.
        for _ in range(600):
            if "stop " in host.log.read_text(encoding="utf-8"):
                break
            time.sleep(0.05)
        assert "stop " in host.log.read_text(encoding="utf-8"), "the teardown never started"
        proc.send_signal(second)
    out, _ = proc.communicate(timeout=90)
    sleeper = int(next(ln for ln in lines if "UP_DONE" in ln).split("sleeper=")[1])
    try:
        os.kill(sleeper, signal.SIGTERM)  # the test's own background sleep, by pid
    except ProcessLookupError:
        pass
    return "".join(lines) + out


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP], ids=["SIGTERM", "SIGHUP"])
def test_a_rehearsal_run_killed_after_up_removes_its_containers_and_volumes(
    tmp_path: Path, sig: int
) -> None:
    host = Host(tmp_path, {"containers": {}, "volumes": {}, "networks": {}})
    out = _start_then_kill(host, sig)
    state = host.state
    assert state["containers"] == {}, out
    assert state["volumes"] == {}, out
    assert not (host.owners / "opentranscribe.owner").exists(), out
    calls = host.log.read_text(encoding="utf-8")
    assert calls.index("logs ") < calls.index("stop "), "evidence is captured before teardown"
    assert "rm -f" not in calls, "never SIGKILL a container"


def test_a_logouts_second_signal_does_not_cut_the_teardown_short(tmp_path: Path) -> None:
    host = Host(tmp_path, {"containers": {}, "volumes": {}, "networks": {}})
    out = _start_then_kill(host, signal.SIGHUP, second=signal.SIGTERM)
    assert host.state["containers"] == {}, out
    assert host.state["volumes"] == {}, out


def test_a_standalone_run_leaves_its_stack_up_and_its_record_behind(tmp_path: Path) -> None:
    host = Host(tmp_path, {"containers": {}, "volumes": {}, "networks": {}})
    done = _preflight(host, "upgrade")
    assert "PREFLIGHT_OK" in done.stdout, done.stdout + done.stderr
    rec = host.owners / "opentranscribe.owner"
    assert rec.is_file()
    text = rec.read_text(encoding="utf-8")
    for field in ("project=opentranscribe", "scenario=upgrade", "test_root=", "pid=", "started="):
        assert field in text
    assert "docker stop" not in host.log.read_text(encoding="utf-8")


# ── (b) the next run's preflight removes a dead run's recorded leftover ─────────────────────


def test_next_preflight_reaps_a_dead_runs_recorded_leftover(tmp_path: Path) -> None:
    host = Host(tmp_path, json.loads(json.dumps(UPGRADE_LEFTOVER)))
    dead_root = host.runs / "ot-reltest-upgrade-20261210-071745" / "from-v0.6.1"
    dead_root.mkdir(parents=True)
    host.record("opentranscribe", root=dead_root)

    done = _preflight(host)

    assert "PREFLIGHT_OK" in done.stdout, done.stdout + done.stderr
    state = host.state
    assert state["containers"] == {} and state["volumes"] == {}
    assert "reaping compose project 'opentranscribe'" in done.stdout
    assert (dead_root / "at-reap" / "diagnostics" / "ps.txt").is_file(), "evidence kept"
    rec = (host.owners / "opentranscribe.owner").read_text(encoding="utf-8")
    assert "scenario=fresh-install" in rec, "the new run then claims the project"


def test_a_fresh_install_cleanup_reaps_an_upgrade_runs_leftover(tmp_path: Path) -> None:
    """65-rehearse's teardown runs test-fresh-install.sh --cleanup; its label is not `upgrade`."""
    host = Host(tmp_path, json.loads(json.dumps(UPGRADE_LEFTOVER)))
    host.record("opentranscribe")
    root = host.runs / "ot-reltest-fresh-install-1"
    root.mkdir()
    done = host.run(
        host.scenario_script("fresh-install", "OT_RELEASE_TEST_KEEP_EVIDENCE=1 gr_cleanup 0"),
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.state["containers"] == {} and host.state["volumes"] == {}


def test_the_reap_tool_removes_a_dead_runsstack(tmp_path: Path) -> None:
    host = Host(tmp_path, json.loads(json.dumps(UPGRADE_LEFTOVER)))
    host.record("opentranscribe")
    done = subprocess.run(  # fixed argv: the repo's own tool
        [_BASH, str(_REAP)], env=host.env(), capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.state["containers"] == {} and host.state["volumes"] == {}


# ── (c) a leftover with no record is still refused ──────────────────────────────────────────


def test_a_leftover_without_a_record_is_refused_and_untouched(tmp_path: Path) -> None:
    host = Host(tmp_path, json.loads(json.dumps(UPGRADE_LEFTOVER)))
    state = host.state
    for c in state["containers"].values():
        c["running"] = False
    host.state_path.write_text(json.dumps(state), encoding="utf-8")

    done = _preflight(host)

    assert done.returncode != 0 and "PREFLIGHT_OK" not in done.stdout
    assert "pre-existing stock volumes found" in done.stderr
    after = host.state
    assert set(after["volumes"]) == set(UPGRADE_LEFTOVER["volumes"])
    assert set(after["containers"]) == set(UPGRADE_LEFTOVER["containers"])


def test_reset_volumes_override_still_works_without_a_record(tmp_path: Path) -> None:
    host = Host(tmp_path, {"containers": {}, "volumes": {}, "networks": {}})
    state = json.loads(json.dumps(UPGRADE_LEFTOVER))
    state["containers"] = {}
    host.state_path.write_text(json.dumps(state), encoding="utf-8")
    done = _preflight(host, OT_RELEASE_TEST_RESET_VOLUMES="1")
    assert "PREFLIGHT_OK" in done.stdout, done.stdout + done.stderr
    assert "opentranscribe_postgres_data" not in host.state["volumes"]


# ── (d) the owner's stacks and live data are never touched ──────────────────────────────────


def test_otfresh_homepage_and_live_marked_volumes_are_never_touched(tmp_path: Path) -> None:
    otfresh = stack("otfresh-dev", None, ["otfresh-dev-backend"], ["otfresh-dev_postgres_data"])
    homepage = stack(
        "opentranscribe_homepage",
        None,
        ["opentranscribe-homepage"],
        ["opentranscribe_homepage_data"],
    )
    leftover = json.loads(json.dumps(UPGRADE_LEFTOVER))
    leftover["volumes"]["opentranscribe_minio_data"]["marker"] = True
    host = Host(tmp_path, merge(otfresh, homepage, leftover))
    # Records that name the owner's projects (a bug or a hand edit) must not authorise anything.
    host.record("otfresh-dev")
    host.record("opentranscribe_homepage")
    host.record("opentranscribe")

    done = host.run(
        host.scenario_script(
            "fresh-install", "if gr_reap_abandoned_stacks; then echo RC=0; else echo RC=$?; fi"
        )
    )

    state = host.state
    for name in ("otfresh-dev-backend", "opentranscribe-homepage"):
        assert state["containers"][name]["running"], done.stdout
    for vol in (
        "otfresh-dev_postgres_data",
        "opentranscribe_homepage_data",
        "opentranscribe_minio_data",
    ):
        assert vol in state["volumes"], done.stdout + done.stderr
    assert "opentranscribe_postgres_data" not in state["volumes"]
    assert "opentranscribe-backend" not in state["containers"]
    assert "live-data marker" in done.stderr
    assert "RC=1" in done.stdout, "a volume stayed, so the reap reports it"
    assert (host.owners / "opentranscribe.owner").exists(), "kept for a later retry"
    calls = host.log.read_text(encoding="utf-8")
    assert "otfresh-dev" not in calls.replace("otfresh-dev_postgres_data", "")
    assert "opentranscribe-homepage" not in calls


def test_an_unlabelled_stock_stack_is_not_torn_down_despite_a_dead_record(
    tmp_path: Path,
) -> None:
    """A real install started under the stock name after the run died wears no test label."""
    real = stack(
        "opentranscribe",
        None,
        ["opentranscribe-backend", "opentranscribe-postgres"],
        ["opentranscribe_postgres_data"],
    )
    host = Host(tmp_path, real)
    host.record("opentranscribe")

    done = host.run(host.scenario_script("fresh-install", "gr_reap_abandoned_stacks || true"))

    state = host.state
    assert all(c["running"] for c in state["containers"].values()), done.stdout + done.stderr
    assert "opentranscribe_postgres_data" in state["volumes"]
    assert "no com.opentranscribe.release-test label" in done.stderr
    calls = host.log.read_text(encoding="utf-8")
    assert "stop " not in calls and "volume rm" not in calls


def test_a_scenario_never_claims_an_owner_project(tmp_path: Path) -> None:
    script = f"""
source "{_GUARDRAILS}" 2>/dev/null
for p in otfresh-dev transcribe-app opentranscribe_homepage opentranscribe-homepage ""; do
    gr_project_reapable "$p" && echo "REAPABLE:$p"
done
for p in opentranscribe ot-reltest-lite; do gr_project_reapable "$p" || echo "REFUSED:$p"; done
"""
    env = {
        **os.environ,
        "TEST_SCENARIO": "fresh-install",
        "TEST_PROJECT_NAME": "ot-reltest-fresh",
        "TEST_ROOT": str(tmp_path / "root"),
        "TEST_LABEL": "a=b",
        "REPO_ROOT": str(_REPO),
        "GR_STOCK_PROJECT": "otfresh-dev",
    }
    done = subprocess.run(  # fixed argv
        [_BASH, "-c", script], env=env, capture_output=True, text=True, timeout=60
    )
    assert "REAPABLE" not in done.stdout, done.stdout
    assert "REFUSED:ot-reltest-lite" not in done.stdout


# ── (e) a live previous run's stack is not touched ──────────────────────────────────────────


def test_a_live_runs_stack_is_not_touched_and_cannot_be_claimed(tmp_path: Path) -> None:
    host = Host(tmp_path, json.loads(json.dumps(UPGRADE_LEFTOVER)))
    host.record("opentranscribe", run="rehearse-still-running")
    with open(host.owners / "opentranscribe.lock", "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        reap = host.run(host.scenario_script("fresh-install", "gr_reap_abandoned_stacks"))
        claim = host.run(
            host.scenario_script(
                "fresh-install", "GR_SCENARIO_PROJECT=opentranscribe gr_claim_scenario_stack"
            )
        )
    assert host.state == UPGRADE_LEFTOVER, reap.stdout + reap.stderr
    assert "belongs to a live run" in reap.stdout
    assert claim.returncode != 0 and "still alive" in claim.stderr
    calls = host.log.read_text(encoding="utf-8")
    assert "stop " not in calls and "volume rm" not in calls


# ── wiring ──────────────────────────────────────────────────────────────────────────────────


def test_the_rehearsal_tears_down_on_every_exit_and_reaps_on_its_own() -> None:
    text = _REHEARSE.read_text(encoding="utf-8")
    assert "export OT_RELEASE_TEST_TEARDOWN_ON_EXIT=1" in text
    assert "trap 'exit 129' HUP" in text
    handler = text[text.index("teardown_scenario_stack_on_interrupt() {") :]
    handler = handler[: handler.index("\n}\n")]
    assert "reap-abandoned-stacks.sh" in handler
    restore = text[text.index("restore_live_stack() {") :]
    restore = restore[: restore.index("\n}\n")]
    ignore, call = (
        restore.index("trap '' INT TERM HUP"),
        restore.index("teardown_scenario_stack_on"),
    )
    assert ignore < call, "a second signal must not cut the interrupt teardown short"
