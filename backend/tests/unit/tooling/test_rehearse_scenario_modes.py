"""65-rehearse.sh runs one scenario on its own (`--scenario <id>`) and records the verdict alone.

Plan 7.3 (fast pipeline, 2026-12-19): the pipeline runs the rehearsal's scenarios as parallel legs
(the stock chain B-stock then A-std on the stock ports; A-tiny, A-small, the older B hops and C
each in a namespace on its own port block; D and H beside them) and then one `--verdict-only`.
These drive the REAL 65-rehearse.sh and rehearse-scenarios.sh in a scratch tree whose scenario
scripts are stubs that log the environment they were started with.
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest

from tests.unit.support._shell_extract import extract_function
from tests.unit.tooling.test_release_cold_model_download import _WRITE_EVIDENCE
from tests.unit.tooling.test_release_cold_model_download import _scratch

#: Logs every call with the namespace, port and GPU mode it got; `--list-sources` names two
#: sources, so the run has a stock hop (v9.9.8) and one namespaced hop (v9.8.0).
_SCENARIO_STUB = """#!/bin/bash
echo "$(basename "$0") ns=${{OT_SCENARIO_NS:-}} port=${{FRONTEND_PORT:-}} gpu=${{TEST_USE_GPU:-}} from=${{FROM_VERSIONS:-}} args=$*" >> {log}
case " $* " in *" --list-sources "*) printf 'v9.9.8\\nv9.8.0\\n'; exit 0 ;; *" --cleanup "*) exit 0 ;; esac
exit ${{STUB_RC:-0}}
"""

#: A docker whose stock project runs a container when FAKE_STOCK_RUNNING is set.
_DOCKER = """#!/bin/bash
[ "$1" = version ] && echo amd64
if [ "$1" = ps ] && [ -n "${FAKE_STOCK_RUNNING:-}" ]; then
  case " $* " in *"label=com.docker.compose.project=opentranscribe "*) echo opentranscribe-backend ;; esac
fi
exit 0
"""


#: This host's three cards as scripts/lib/gpu_slots.py reads them; no compute app on any.
_NVIDIA_SMI = """#!/bin/bash
case "$*" in
  *--query-gpu=*) printf '0, GPU-a, 49140\\n1, GPU-b, 12288\\n2, GPU-c, 49140\\n' ;;
esac
exit 0
"""


def _repo(tmp_path: Path) -> tuple[Path, Path]:
    repo, _ = _scratch(tmp_path, _WRITE_EVIDENCE.format(run_rc=0, rc=0))
    log = tmp_path / "calls.log"
    for name in (
        "test-fresh-install.sh",
        "test-upgrade.sh",
        "test-lite-mode.sh",
        "test-offline-install.sh",
    ):
        script = repo / "scripts" / "release-tests" / name
        script.write_text(_SCENARIO_STUB.format(log=log))
        script.chmod(0o755)
    (tmp_path / "bin" / "docker").write_text(_DOCKER)
    nvidia_smi = tmp_path / "bin" / "nvidia-smi"
    nvidia_smi.write_text(_NVIDIA_SMI)
    nvidia_smi.chmod(0o755)
    return repo, log


def _calls(log: Path) -> str:
    """What the stub scenarios logged; nothing when none was started."""
    return log.read_text() if log.exists() else ""


def _stage(repo: Path, *args: str, **env_extra: str) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": f"{repo.parent / 'bin'}:/usr/bin:/bin",
        "OT_TEST_RUNS_DIR": str(repo.parent / "test-runs"),
        "RELEASE_VERSION": "v9.9.9",
        "JSON_OUT": "true",
        "TO_BRANCH": "master",
        "OT_HELM_GPU_UUID": "GPU-test",
        "COLD_CACHE_ROOT": str(repo.parent / "coldcache"),
        "OT_REHEARSE_STATE_DIR": str(repo.parent / "state"),
        "TEST_GPU_DEVICE_ID": "1",
        "OT_GPU_BOOKED": "1",
        "OFFLINE_MODEL_CACHE_SOURCE": str(repo.parent / "model-cache"),
        **env_extra,
    }
    return subprocess.run(
        [str(repo / "scripts/release/65-rehearse.sh"), *args, "v9.9.9"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _ids(repo: Path) -> list[str]:
    proc = subprocess.run(
        [
            "bash",
            "-c",
            'REPO_ROOT="$1"; VERSION=v9.9.9; cd "$1"; source scripts/release/rehearse-scenarios.sh; '
            'for id in $(rh_scenario_ids); do echo "$id|$(rh_scenario_ns "$id")|$(rh_scenario_block "$id")"; done',
            "_",
            str(repo),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
        env={"PATH": "/usr/bin:/bin", "OT_REHEARSE_STATE_DIR": str(repo.parent / "state")},
    )
    return proc.stdout.split()


@pytest.mark.unit
def test_scenario_ids_put_the_stock_chain_first_and_namespace_the_rest(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path)
    assert _ids(repo) == [
        "D||",
        "B-stock||",
        "A-std||",
        "A-tiny|ot-reltest-a-tiny|rh-a-tiny",
        "A-small|ot-reltest-a-small|rh-a-small",
        "B-v9.8.0|ot-reltest-b-v980|rh-b-1",
        "C|ot-reltest-c|rh-c",
        "O|ot-reltest-o|rh-o",
        "H||",
    ]


@pytest.mark.unit
def test_one_namespaced_scenario_runs_alone_on_its_block(tmp_path: Path) -> None:
    repo, log = _repo(tmp_path)
    proc = _stage(repo, "--scenario", "A-tiny")
    assert proc.returncode == 0, proc.stderr
    calls = [c for c in _calls(log).splitlines() if "--list-sources" not in c]
    run = [c for c in calls if "--cleanup" not in c]
    assert run == [
        "test-fresh-install.sh ns=ot-reltest-a-tiny port=6473 gpu=false from= args=--yes --footprint tiny"
    ], calls
    teardown = [c for c in calls if "--cleanup" in c]
    assert teardown and all("ns=ot-reltest-a-tiny" in c for c in teardown), calls
    rc_line = (tmp_path / "state" / "A-tiny.rc").read_text().split("\t")
    assert rc_line[0] == "0"
    assert not (tmp_path / "state" / "A-std.rc").exists(), "one scenario ran, not the stage"


@pytest.mark.unit
def test_scenario_o_runs_in_its_namespace_without_a_gpu_and_tears_down_only_it(
    tmp_path: Path,
) -> None:
    repo, log = _repo(tmp_path)
    proc = _stage(repo, "--scenario", "O")
    assert proc.returncode == 0, proc.stderr
    calls = [c for c in _calls(log).splitlines() if "--list-sources" not in c]
    run = [c for c in calls if "--cleanup" not in c]
    assert run == [
        "test-offline-install.sh ns=ot-reltest-o port=7473 gpu=false from= args=--build --yes"
    ], calls
    teardown = [c for c in calls if "--cleanup" in c]
    assert teardown and all("ns=ot-reltest-o" in c for c in teardown), calls


#: The offline scenario stand-in: logs the image tag and engine image it was handed.
_OFFLINE_TAG_STUB = """#!/bin/bash
echo "tag=${OT_IMAGE_TAG:-<unset>} engine=${OT_ENGINE_IMAGE:-<unset>} args=$*" >> "$STUB_LOG"
exit 0
"""


@pytest.mark.unit
def test_scenario_o_builds_and_tears_down_with_the_release_images(tmp_path: Path) -> None:
    """D-053 (W2): O used to package and run whatever :latest was on the host."""
    repo, _ = _repo(tmp_path)
    log = tmp_path / "offline.log"
    stub = repo / "scripts" / "release-tests" / "test-offline-install.sh"
    stub.write_text(_OFFLINE_TAG_STUB)
    proc = _stage(repo, "--scenario", "O", STUB_LOG=str(log))
    assert proc.returncode == 0, proc.stderr
    calls = log.read_text().splitlines()
    run = [c for c in calls if "--build" in c]
    assert run == [
        "tag=v9.9.9 engine=davidamacey/opentranscribe-engine:v9.9.9 args=--build --yes"
    ], calls
    teardown = [c for c in calls if "--cleanup" in c]
    assert teardown and all(c.startswith("tag=v9.9.9 ") for c in teardown), calls


@pytest.mark.unit
def test_scenario_o_without_a_model_cache_is_not_measured_and_builds_nothing(
    tmp_path: Path,
) -> None:
    repo, log = _repo(tmp_path)
    proc = _stage(repo, "--scenario", "O", OFFLINE_MODEL_CACHE_SOURCE="")
    assert proc.returncode == 3, proc.stderr
    assert not [c for c in _calls(log).splitlines() if "--build" in c]
    assert (tmp_path / "state" / "O.rc").read_text().split("\t")[0] == "3"


@pytest.mark.unit
def test_a_failed_scenario_records_its_rc(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path)
    proc = _stage(repo, "--scenario", "C", STUB_RC="1")
    assert proc.returncode == 1, proc.stderr
    assert (tmp_path / "state" / "C.rc").read_text().startswith("1\t")


@pytest.mark.unit
def test_an_older_hop_upgrades_from_its_own_source_in_its_namespace(tmp_path: Path) -> None:
    repo, log = _repo(tmp_path)
    proc = _stage(repo, "--scenario", "B-v9.8.0")
    assert proc.returncode == 0, proc.stderr
    run = [c for c in _calls(log).splitlines() if "--cleanup" not in c and "--list" not in c]
    assert run == ["test-upgrade.sh ns=ot-reltest-b-v980 port=6273 gpu= from=v9.8.0 args=--yes"], (
        run
    )


#: `test-upgrade.sh --list-sources` for a substituted hop: `<tag><TAB><note>` (lib/versions.sh).
_NOTED_SOURCES_STUB = """#!/bin/bash
echo "$(basename "$0") ns=${OT_SCENARIO_NS:-} from=${FROM_VERSIONS:-} args=$*" >> "$STUB_LOG"
case " $* " in
  *" --list-sources "*) printf 'v9.9.8\\nv9.8.0\\tsubstituted: no installable release in v9.8\\n'; exit 0 ;;
esac
exit 0
"""


@pytest.mark.unit
def test_a_substituted_hop_keeps_its_id_block_and_source_without_the_note(
    tmp_path: Path,
) -> None:
    """D-053 (W8): the substitution note after the tab is never part of a scenario id or source."""
    repo, _ = _repo(tmp_path)
    log = tmp_path / "noted.log"
    stub = repo / "scripts" / "release-tests" / "test-upgrade.sh"
    stub.write_text(_NOTED_SOURCES_STUB)
    assert "B-v9.8.0|ot-reltest-b-v980|rh-b-1" in _ids(repo)
    proc = _stage(repo, "--scenario", "B-v9.8.0", STUB_LOG=str(log))
    assert proc.returncode == 0, proc.stderr
    run = [c for c in log.read_text().splitlines() if "--cleanup" not in c and "--list" not in c]
    assert run == ["test-upgrade.sh ns=ot-reltest-b-v980 from=v9.8.0 args=--yes"], run
    assert (tmp_path / "state" / "B-v9.8.0.rc").read_text().startswith("0\t")


@pytest.mark.unit
def test_the_stock_hop_upgrades_from_the_newest_source_on_stock_ports(tmp_path: Path) -> None:
    repo, log = _repo(tmp_path)
    proc = _stage(repo, "--scenario", "B-stock")
    assert proc.returncode == 0, proc.stderr
    run = [c for c in _calls(log).splitlines() if "--cleanup" not in c and "--list" not in c]
    assert run == ["test-upgrade.sh ns= port= gpu= from=v9.9.8 args=--yes"], run
    assert (tmp_path / "state" / "B-stock.field").read_text().startswith("pass")


@pytest.mark.unit
def test_a_stock_scenario_refuses_while_the_stock_project_runs(tmp_path: Path) -> None:
    repo, log = _repo(tmp_path)
    proc = _stage(repo, "--scenario", "A-std", FAKE_STOCK_RUNNING="1")
    assert proc.returncode == 3, proc.stderr
    assert "test-fresh-install.sh ns= " not in _calls(log)
    assert (tmp_path / "state" / "A-std.field").read_text().startswith("fail")


@pytest.mark.unit
def test_a_namespaced_scenario_runs_beside_the_stock_chain(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path)
    proc = _stage(repo, "--scenario", "A-small", FAKE_STOCK_RUNNING="1")
    assert proc.returncode == 0, proc.stderr


@pytest.mark.unit
def test_gpu_zero_is_refused_without_a_booking(tmp_path: Path) -> None:
    repo, log = _repo(tmp_path)
    proc = _stage(repo, "--scenario", "A-small", TEST_GPU_DEVICE_ID="0", OT_GPU_BOOKED="0")
    assert proc.returncode == 3, proc.stderr
    started = [c for c in _calls(log).splitlines() if "--cleanup" not in c and "--list" not in c]
    assert not started, started


@pytest.mark.unit
def test_a_booked_second_card_is_accepted(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path)
    proc = _stage(repo, "--scenario", "A-small", TEST_GPU_DEVICE_ID="2", OT_GPU_BOOKED="1,2")
    assert proc.returncode == 0, proc.stderr


def _verdict(repo: Path) -> tuple[int, dict[str, str], str]:
    proc = _stage(repo, "--verdict-only")
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    return proc.returncode, {c["id"]: c["outcome"] for c in payload["criteria"]}, proc.stderr


@pytest.mark.unit
def test_verdict_only_records_what_the_scheduled_scenarios_left(tmp_path: Path) -> None:
    repo, log = _repo(tmp_path)
    for sid in ("D", "B-stock", "A-std", "A-tiny", "A-small", "B-v9.8.0", "C", "O", "H"):
        assert _stage(repo, "--scenario", sid).returncode == 0, sid
    calls_before = _calls(log)
    rc, outcomes, err = _verdict(repo)
    assert _calls(log) == calls_before, "the verdict ran a scenario"
    for cid in (
        "live-stack-stopped",
        "fresh-install",
        "upgrade-from-previous",
        "lite-mode",
        "offline-install",
    ):
        assert outcomes[cid] == "pass", (cid, outcomes, err)
    assert outcomes["helm-cpu-install"] == "pass", outcomes


@pytest.mark.unit
def test_verdict_only_reads_a_missing_scenario_as_not_measured(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path)
    for sid in ("D", "B-stock", "A-std", "A-tiny", "A-small", "C", "O", "H"):  # B-v9.8.0 never ran
        _stage(repo, "--scenario", sid)
    rc, outcomes, _ = _verdict(repo)
    assert outcomes["upgrade-from-previous"] == "not-measured", outcomes
    assert rc == 3


@pytest.mark.unit
def test_verdict_only_rolls_hops_up_with_failure_over_not_measured(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path)
    for sid in ("D", "B-stock", "A-std", "A-tiny", "A-small", "C", "O", "H"):
        _stage(repo, "--scenario", sid)
    _stage(repo, "--scenario", "B-v9.8.0", STUB_RC="1")
    rc, outcomes, _ = _verdict(repo)
    assert outcomes["upgrade-from-previous"] == "fail" and rc == 1, outcomes


@pytest.mark.unit
def test_verdict_only_ignores_an_rc_recorded_for_another_commit(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path)
    _stage(repo, "--scenario", "C")
    state = tmp_path / "state" / "C.rc"
    state.write_text("0\tdeadbeef\t2026-01-01T00:00:00Z\n")
    _, outcomes, _ = _verdict(repo)
    assert outcomes["lite-mode"] == "not-measured", outcomes


# ── Pre-flight R4 (2026-12-21): two upgrade legs list the sources on the same tick ──────────────
# Both wrote one `upgrade-sources.tmp` in the shared state folder. A leg that truncated it while the
# other was moving it into place handed that leg an empty list (rc 3). A slow `mv` in the first leg
# and a slow source list in the second put the truncation inside that window every time.

SCENARIOS_LIB = (
    Path(__file__).resolve().parents[4] / "scripts" / "release" / "rehearse-scenarios.sh"
)
_SOURCES_STUB = """#!/bin/bash
sleep "${STUB_DELAY:-0}"
printf 'v0.6.1\\nv0.6.0\\n'
"""
_SLOW_MV = """#!/bin/bash
sleep "${MV_DELAY:-0}"
exec /usr/bin/mv "$@"
"""


def test_two_legs_listing_the_upgrade_sources_at_once_both_get_the_list(tmp_path: Path) -> None:
    lister = tmp_path / "scripts" / "release-tests" / "test-upgrade.sh"
    lister.parent.mkdir(parents=True)
    lister.write_text(_SOURCES_STUB)
    lister.chmod(0o755)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "mv").write_text(_SLOW_MV)
    (bin_dir / "mv").chmod(0o755)
    body = extract_function(SCENARIOS_LIB, "rh_upgrade_sources_raw")
    script = f'RH_STATE_DIR="{tmp_path / "state"}"\n{body}\nrh_upgrade_sources_raw\n'

    def leg(stub_delay: str, mv_delay: str) -> subprocess.Popen[str]:
        env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "STUB_DELAY": stub_delay, "MV_DELAY": mv_delay}
        return subprocess.Popen(
            ["bash", "-c", script],
            cwd=tmp_path,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    first = leg("0", "1")
    # The second leg starts once the first has written its list and is inside its (slow) move.
    state, deadline = tmp_path / "state", time.monotonic() + 30
    while not (state.is_dir() and any(f.stat().st_size for f in state.iterdir())):
        assert time.monotonic() < deadline and first.poll() is None, "the first leg never wrote"
    second = leg("2", "0")
    for proc in (first, second):
        out, err = proc.communicate(timeout=60)
        assert out.split() == ["v0.6.1", "v0.6.0"], (out, err)
    assert sorted(p.name for p in (tmp_path / "state").iterdir()) == ["upgrade-sources"]
