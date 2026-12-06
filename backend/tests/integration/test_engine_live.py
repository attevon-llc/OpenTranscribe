"""Live-stack check that the engine serves and sits on the card it was given.

Replaces the three sidecar suites (`test_diar_native_smoke_live`, `..._cross_card_placement_live`,
`..._multigpu_provider_live`), whose container no longer exists: `ot-engine` is a service of every
stack. Two properties, each able to fail alone:

* `scripts/engine-smoke.sh` passes against the stack under test (ready, every model set verified,
  no restarts, GPU-resident on a GPU profile). The engine is never optional, so an absent
  container FAILS here, it does not skip.
* Placement, by process rather than by the compose `device_ids:` reservation: on a GPU profile
  the engine's pid holds CUDA memory on the card `ENGINE_GPU_DEVICE_ID` (else `GPU_DEVICE_ID`,
  else 1) names in nvidia-smi's PCI order, and never on GPU 0. On the cpu profile the container
  carries no device reservation at all.

Run: `cd backend && pytest -m "integration or gpu" tests/integration/test_engine_live.py`
(`POSTGRES_PORT=<offset+5176>` selects a `--fresh` stack, as for every live-stack test).
"""

from __future__ import annotations

import csv
import io
import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.compose_project import compose_project_name
from tests.compose_project import compose_service_container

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
        [str(REPO / "scripts" / "engine-smoke.sh"), "--json", "--project", compose_project_name()],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, (
        f"engine-smoke.sh exit {proc.returncode}: {proc.stdout}{proc.stderr}"
    )
    assert json.loads(proc.stdout.strip().splitlines()[-1])["status"] == "pass"


def test_engine_sits_on_its_configured_card_and_never_on_gpu_zero() -> None:
    container = _engine()
    profile = _docker("exec", container, "printenv", "OT_ENGINE__GPU__PROFILE")
    requests = json.loads(
        _docker("inspect", container, "--format", "{{json .HostConfig.DeviceRequests}}")
    )

    if profile == "cpu":
        assert not requests, f"a cpu-profile engine carries a GPU reservation: {requests}"
        return

    expected = int(os.environ.get("ENGINE_GPU_DEVICE_ID") or os.environ.get("GPU_DEVICE_ID") or "1")
    assert expected != 0, "GPU 0 runs unrelated work and must never be assigned to the engine"

    gpus = subprocess.run(
        ["nvidia-smi", "--query-gpu=index,uuid", "--format=csv,noheader"],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    ).stdout
    uuid_to_index = {r[1].strip(): int(r[0]) for r in csv.reader(io.StringIO(gpus)) if len(r) == 2}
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
    cards = {
        uuid_to_index[r[1].strip()]
        for r in csv.reader(io.StringIO(apps))
        if len(r) == 2 and r[0].strip() in engine_pids and r[1].strip() in uuid_to_index
    }

    assert cards, "no engine process holds a CUDA context on any card"
    assert 0 not in cards, f"the engine holds memory on GPU 0 (cards: {sorted(cards)})"
    assert cards == {expected}, f"engine is on card(s) {sorted(cards)}, configured for {expected}"
