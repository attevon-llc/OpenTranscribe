"""The rehearsal refuses host residue ONCE, before Scenario D, not per scenario after it (RH-1).

Rehearsal run 5 (2026-12-10): Scenario D spent 448 s downloading models, then Scenario A's preflight
refused the stopped containers and stock volumes an unrecorded run had left, and every later scenario
followed. The checks were right; they ran too late. `scripts/release-tests/rehearse-preflight.sh` runs
the same questions as `gr_preflight` (`gr_preflight_stage_residue` in `lib/guardrails.sh`) and
`65-rehearse.sh` runs it before D, in the full stage and in `--cold-cache-only`.

The real library runs against the stateful fake ``docker`` of ``_fake_docker_daemon.py`` and a fake
``ss`` on PATH, so the host's own containers and listening ports never reach a verdict.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.unit.tooling._fake_docker_daemon import FAKE_DOCKER
from tests.unit.tooling._fake_docker_daemon import REPO
from tests.unit.tooling._fake_docker_daemon import UPGRADE_LEFTOVER
from tests.unit.tooling._fake_docker_daemon import Host
from tests.unit.tooling._fake_docker_daemon import stack
from tests.unit.tooling.test_release_cold_model_download import _scratch

pytestmark = pytest.mark.unit

PREFLIGHT = REPO / "scripts" / "release-tests" / "rehearse-preflight.sh"
EMPTY: dict = {"containers": {}, "volumes": {}, "networks": {}}

#: Run 5's host: a stock project's STOPPED containers, no release-test label and no ownership
#: record, holding the stock data volume.
RUN5_LEFTOVER = stack(
    "opentranscribe", None, ["opentranscribe-postgres"], ["opentranscribe_postgres_data"]
)
RUN5_LEFTOVER["containers"]["opentranscribe-postgres"]["running"] = False


def _fake_ss(bindir: Path, ports: list[int]) -> None:
    """``ss -tlnH`` printing one LISTEN row per port; the host's real sockets never answer."""
    rows = "".join(f"LISTEN 0 4096 0.0.0.0:{p} 0.0.0.0:*\\n" for p in ports)
    ss = bindir / "ss"
    ss.write_text(f'#!/bin/bash\nprintf "{rows}"\n', encoding="utf-8")
    ss.chmod(0o755)


def _host(tmp_path: Path, state: dict, ports: list[int] | None = None) -> Host:
    host = Host(tmp_path, state)
    _fake_ss(host.bindir, ports or [])
    return host


def _preflight(host: Host, **extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # fixed argv: the repo's own preflight script
        [str(PREFLIGHT)], env=host.env(**extra), capture_output=True, text=True, timeout=120
    )


def test_a_clean_host_passes(tmp_path: Path) -> None:
    """CONTROL: without it, a preflight that refused everything would pass every test below."""
    proc = _preflight(_host(tmp_path, EMPTY))
    assert proc.returncode == 0, proc.stderr


def test_unrecorded_stock_volumes_refuse_with_exit_3_and_are_left_alone(tmp_path: Path) -> None:
    """Scenario A's gr_check_stale_stock_volumes refuses them; say so before D, delete nothing."""
    state = stack("opentranscribe", None, [], ["opentranscribe_postgres_data"])
    host = _host(tmp_path, state)

    proc = _preflight(host)

    assert proc.returncode == 3, proc.stderr
    assert "opentranscribe_postgres_data" in proc.stderr
    assert "OT_RELEASE_TEST_RESET_VOLUMES=1" in proc.stderr, "the cleanup command must be named"
    assert host.state["volumes"] == state["volumes"], "the preflight must remove nothing it found"


def test_run5_unlabelled_holders_name_the_compose_down(tmp_path: Path) -> None:
    """Run 5's shape: the holders carry no release-test label, so no scenario may remove them.

    Even with the reset opt-in the volume cannot go while they hold it; the fix is the compose
    project's own `down`, named exactly.
    """
    host = _host(tmp_path, RUN5_LEFTOVER)

    for extra in ({}, {"OT_RELEASE_TEST_RESET_VOLUMES": "1"}):
        proc = _preflight(host, **extra)
        assert proc.returncode == 3, (extra, proc.stderr)
        assert "docker compose -p opentranscribe down --remove-orphans" in proc.stderr, proc.stderr
    assert host.state["containers"] == RUN5_LEFTOVER["containers"]
    assert host.state["volumes"] == RUN5_LEFTOVER["volumes"]


def test_a_marked_volume_refuses_even_under_the_reset_opt_in(tmp_path: Path) -> None:
    state = stack("opentranscribe", None, [], ["opentranscribe_postgres_data"])
    state["volumes"]["opentranscribe_postgres_data"]["marker"] = True
    host = _host(tmp_path, state)

    proc = _preflight(host, OT_RELEASE_TEST_RESET_VOLUMES="1")

    assert proc.returncode == 3, proc.stderr
    assert "live-data marker" in proc.stderr, proc.stderr
    assert host.state["volumes"] == state["volumes"]


def test_labelled_stock_volumes_under_the_reset_opt_in_pass(tmp_path: Path) -> None:
    """CONTROL for the two above: what the scenario itself would remove is not residue to refuse.

    Stopped, labelled holders: gr_reclaim_aborted_run_holders removes them, then the volumes go.
    """
    state = json.loads(json.dumps(UPGRADE_LEFTOVER))
    for container in state["containers"].values():
        container["running"] = False
    host = _host(tmp_path, state)

    proc = _preflight(host, OT_RELEASE_TEST_RESET_VOLUMES="1")

    assert proc.returncode == 0, proc.stderr


def test_a_dead_runs_recorded_stack_is_reaped_not_refused(tmp_path: Path) -> None:
    """gr_preflight reaps a stack whose recorded owner is dead first; the stage check does too."""
    host = _host(tmp_path, UPGRADE_LEFTOVER)
    host.record("opentranscribe")

    proc = _preflight(host)

    assert proc.returncode == 0, proc.stderr
    assert host.state["containers"] == {}, "the recorded dead-owner stack must have been reaped"


def test_a_running_stock_container_refuses_unless_it_is_the_live_stack(tmp_path: Path) -> None:
    """The stage stops the live stack itself, so its containers are not residue; anything else is."""
    state = stack("transcribe-app", None, ["transcribe-app-backend-1"], [])
    host = _host(tmp_path, state)

    refused = _preflight(host)
    live = _preflight(host, OT_REHEARSE_LIVE_NAMES="transcribe-app-backend-1")

    assert refused.returncode == 3, refused.stderr
    assert "transcribe-app-backend-1" in refused.stderr
    assert "./opentr.sh stop" in refused.stderr, refused.stderr
    assert live.returncode == 0, live.stderr


def test_a_held_stock_port_refuses_unless_the_live_stack_publishes_it(tmp_path: Path) -> None:
    state = stack("transcribe-app", None, ["transcribe-app-postgres-1"], [])
    state["containers"]["transcribe-app-postgres-1"]["ports"] = [5176]
    host = _host(tmp_path, EMPTY, ports=[5176])

    refused = _preflight(host)
    host.state_path.write_text(json.dumps(state), encoding="utf-8")
    live = _preflight(host, OT_REHEARSE_LIVE_NAMES="transcribe-app-postgres-1")

    assert refused.returncode == 3, refused.stderr
    assert "5176" in refused.stderr
    assert live.returncode == 0, live.stderr


# ── the stage: refused before Scenario D, in both entry points ───────────────────────────────


def _stage(tmp_path: Path, state: dict) -> tuple[Path, Path, Host]:
    repo, markers = _scratch(tmp_path, "exit 0")
    real = REPO / "scripts" / "release-tests"
    dest = repo / "scripts" / "release-tests"
    shutil.copytree(real / "lib", dest / "lib", dirs_exist_ok=True)
    for name in ("rehearse-preflight.sh", "reap-abandoned-stacks.sh"):
        shutil.copy(real / name, dest / name)
    host_dir = tmp_path / "host"
    host_dir.mkdir()
    host = _host(host_dir, state)
    bindir = tmp_path / "bin"
    (bindir / "docker").write_text(FAKE_DOCKER.replace("__PY__", sys.executable))
    shutil.copy(host.bindir / "ss", bindir / "ss")
    return repo, markers, host


def _run_stage(repo: Path, host: Host, *args: str) -> subprocess.CompletedProcess[str]:
    env = host.env(
        PATH=f"{repo.parent / 'bin'}:/usr/bin:/bin",
        RELEASE_VERSION="v9.9.9",
        TO_BRANCH="master",
        OT_HELM_GPU_UUID="GPU-test",
        COLD_CACHE_ROOT=str(repo.parent / "coldcache"),
        REPO_ROOT=str(repo),
    )
    return subprocess.run(  # fixed argv: the scratch copy of the real stage
        [str(repo / "scripts/release/65-rehearse.sh"), *args, "v9.9.9"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


@pytest.mark.parametrize("args", [(), ("--cold-cache-only",)], ids=["rehearse", "cold-cache-only"])
def test_residue_stops_the_stage_with_exit_3_before_scenario_d(
    tmp_path: Path, args: tuple[str, ...]
) -> None:
    repo, markers, host = _stage(tmp_path, RUN5_LEFTOVER)

    proc = _run_stage(repo, host, *args)

    assert proc.returncode == 3, proc.stderr
    assert not (markers / "cold.log").exists(), "Scenario D ran before the residue check refused"
    assert "docker compose -p opentranscribe down --remove-orphans" in proc.stderr, proc.stderr


def test_a_clean_host_reaches_scenario_d(tmp_path: Path) -> None:
    """CONTROL: the stage check must not refuse a clean host, or D would never run at all."""
    repo, markers, host = _stage(tmp_path, EMPTY)

    proc = _run_stage(repo, host, "--cold-cache-only")

    assert (markers / "cold.log").exists(), proc.stderr


def test_a_namespace_refuses_its_own_leftover(tmp_path: Path) -> None:
    """Plan 7.2: the stage asks the same questions for every namespace of the run."""
    state = stack(
        "ot-reltest-a-tiny",
        None,
        ["ot-reltest-a-tiny-postgres"],
        ["ot-reltest-a-tiny_postgres_data"],
    )
    state["containers"]["ot-reltest-a-tiny-postgres"]["running"] = True
    host = _host(tmp_path, state)

    proc = _preflight(host, OT_SCENARIO_NS="ot-reltest-a-tiny")

    assert proc.returncode == 3, proc.stderr
    assert "ot-reltest-a-tiny-postgres" in proc.stderr, proc.stderr
    assert host.state["volumes"] == state["volumes"], "the preflight must remove nothing it found"


def test_a_namespace_is_not_refused_by_the_stock_chain_running_beside_it(tmp_path: Path) -> None:
    state = stack("opentranscribe", None, ["opentranscribe-backend"], [])
    state["containers"]["opentranscribe-backend"]["running"] = True
    host = _host(tmp_path, state, ports=[5173])

    assert (
        _preflight(host, OT_SCENARIO_NS="ot-reltest-a-tiny", GR_STAGE_PORTS="6473").returncode == 0
    )
    # CONTROL: the stock question still refuses the same host.
    assert _preflight(host).returncode == 3


def test_the_stage_asks_for_every_namespace_of_the_run() -> None:
    stage = (REPO / "scripts" / "release" / "65-rehearse.sh").read_text(encoding="utf-8")
    body = stage[stage.index("stage_residue_clean() {") :].split("\n}\n", 1)[0]
    assert "rh_scenario_ids" in body and "rh_enter_namespace" in body
    assert 'GR_STAGE_PORTS="$(sc_ports' in body
