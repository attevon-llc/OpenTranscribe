"""Live-stack check that the engine serves and sits on the card it was given.

Replaces the three sidecar suites (`test_diar_native_smoke_live`, `..._cross_card_placement_live`,
`..._multigpu_provider_live`), whose container no longer exists: `ot-engine` is a service of every
stack. Two properties, each able to fail alone:

* `scripts/engine/engine-smoke.sh` passes against the stack under test (ready, every model set verified,
  no restarts, GPU-resident on a GPU profile). The engine is never optional, so an absent
  container FAILS here, it does not skip.
* Placement, by process rather than by the compose `device_ids:` reservation: on a GPU profile
  the engine's pid holds CUDA memory on the card it is declared on (`OT_ENGINE__GPU__DECLARED`,
  a PCI bus id, which the overlay derives from `ENGINE_GPU_DEVICE_ID` / `GPU_DEVICE_ID`, else
  card 1) and on none of its forbidden cards (GPU 0). On the cpu profile the container
  carries no device reservation at all.

Run: `cd backend && pytest -m "integration or gpu" tests/integration/test_engine_live.py`
(`POSTGRES_PORT=<offset+5176>` selects a `--fresh` stack, as for every live-stack test).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.fixtures.compose_project import compose_project_name
from tests.fixtures.compose_project import compose_service_container
from tests.fixtures.engine_placement import declared_bus_ids
from tests.fixtures.engine_placement import engine_card_bus_ids

pytestmark = [pytest.mark.integration, pytest.mark.gpu]

REPO = Path(__file__).resolve().parents[3]


def _engine() -> str:
    container = compose_service_container("ot-engine")
    assert container is not None, (
        "no running ot-engine container in the project under test: the engine is part of every "
        "stack, so this is a defect, not an absent optional dependency"
    )
    return container


def _docker(*args: str) -> str:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=30, check=True
    ).stdout.strip()


def test_engine_smoke_passes_against_the_stack_under_test() -> None:
    _engine()
    proc = subprocess.run(
        [
            str(REPO / "scripts" / "engine" / "engine-smoke.sh"),
            "--json",
            "--project",
            compose_project_name(),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, (
        f"engine-smoke.sh exit {proc.returncode}: {proc.stdout}{proc.stderr}"
    )
    assert json.loads(proc.stdout.strip().splitlines()[-1])["status"] == "pass"


def test_engine_sits_on_its_declared_card_and_never_on_a_forbidden_one() -> None:
    container = _engine()
    profile = _docker("exec", container, "printenv", "OT_ENGINE__GPU__PROFILE")
    requests = json.loads(
        _docker("inspect", container, "--format", "{{json .HostConfig.DeviceRequests}}")
    )

    if profile == "cpu":
        assert not requests, f"a cpu-profile engine carries a GPU reservation: {requests}"
        return

    # By bus id, the engine's own form of "which card": the gate container is given one card and
    # nvidia-smi inside it numbers that card 0, so an index would read GPU 0 for an engine on card 1.
    def _engine_env(name: str) -> str:
        return _docker("exec", container, "sh", "-c", f'printf %s "${{{name}:-}}"')

    declared_raw = _engine_env("OT_ENGINE__GPU__DECLARED")
    assert declared_raw, "a GPU-profile engine has no OT_ENGINE__GPU__DECLARED card"
    declared, forbidden = declared_bus_ids(declared_raw, _engine_env("OT_ENGINE__GPU__FORBIDDEN"))

    gpus = subprocess.run(
        ["nvidia-smi", "--query-gpu=pci.bus_id,uuid", "--format=csv,noheader"],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    ).stdout
    engine_pids = {
        line.strip()
        for line in _docker("top", container, "-eo", "pid").splitlines()[1:]
        if line.strip()
    }
    apps = subprocess.run(
        ["nvidia-smi", "--query-compute-apps=pid,gpu_uuid", "--format=csv,noheader"],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    ).stdout
    cards = engine_card_bus_ids(gpus, apps, engine_pids)

    assert cards, "no engine process holds a CUDA context on any card"
    assert not cards & forbidden, f"the engine holds memory on a forbidden card: {sorted(cards)}"
    assert cards == {declared}, f"engine is on card(s) {sorted(cards)}, declared {declared}"
