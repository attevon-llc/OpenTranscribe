"""The system table: unique stacks, the Parakeet arm, and the cgroups sampled for CPU seconds."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from paper_bench import plan
from paper_bench import run
from paper_bench import schema
from paper_bench.systems import ACCURACY_LEGS
from paper_bench.systems import SYSTEMS
from paper_bench.systems import TIMING_LEGS

pytestmark = pytest.mark.unit


def test_every_system_has_its_own_fresh_stack_and_port_offset():
    assert len({s.fresh_name for s in SYSTEMS.values()}) == len(SYSTEMS)
    assert len({s.port_offset for s in SYSTEMS.values()}) == len(SYSTEMS)
    assert set(SYSTEMS) == set(schema.SYSTEM_IDS)


def test_the_parakeet_arm_is_c_with_the_parakeet_family_and_a_leg_of_its_own():
    pk, c = SYSTEMS["C-pk"], SYSTEMS["C"]
    assert (pk.worktree, pk.start_flags) == (c.worktree, c.start_flags)
    assert pk.bench_flags == ("--asr-family", "parakeet", "--asr-runtime", "scriptrs")
    assert ACCURACY_LEGS["A-pk"].system == "C-pk" and TIMING_LEGS["T-C-pk"] == "C-pk"
    lines: list[str] = []
    opts = run.Options(dry_run=True, window_id="d", sets=("paper_timing_t3",), only=("IS1009a",))
    assert run.accuracy_leg("A-pk", opts, lines.append) == 0
    text = "\n".join(lines)
    assert "opentr.sh start dev --fresh ppk --port-offset 721" in text.replace("'", "")
    assert "--asr-family parakeet --asr-runtime scriptrs" in text


def test_a_run_file_of_the_parakeet_arm_validates():
    doc = {
        "schema": "ot-paper-run/v1",
        "leg": "A-pk",
        "window_id": "w",
        "pass": {"index": 0, "kind": "accuracy", "start_utc": "a", "end_utc": "b"},
        "system": {"id": "C-pk", "code_commit": "abcdef0123"},
        "identity": {"commit": "abcdef0123", "gpu": {"index": 1}},
        "gpu": {"index": 1, "pci_bus_id": "x", "emulated": False},
        "files": [{"recording_id": "r", "duration_s": 1.0, "status": "completed", "wall_s": 0.1}],
        "raw": {"dir": "/r"},
    }
    assert schema.validate_run(doc).system.id == "C-pk"


def test_the_cpu_cgroups_are_the_systems_own_services_by_compose_label():
    seen: list[list[str]] = []

    def fake(cmd, **_):
        seen.append(cmd)
        service = cmd[cmd.index("--filter", 3) + 1].split("=")[-1]
        return SimpleNamespace(stdout="" if service == "diar-native" else f"id-{service}\n")

    got = plan.service_containers(SYSTEMS["B"], fake)
    assert got == ["id-backend", "id-celery-worker"]
    assert all("label=com.docker.compose.project=otfresh-ppb" in c for c in seen)
    assert plan.service_containers(SYSTEMS["C"], fake) == ["id-backend", "id-ot-engine"]
    assert "engine" not in {s for spec in SYSTEMS.values() for s in spec.cpu_services}


def test_the_sampler_is_built_with_the_systems_containers(monkeypatch):
    made: list[tuple] = []
    monkeypatch.setattr(run.gt, "GpuTelemetrySampler", lambda gpu, names: made.append((gpu, names)))
    monkeypatch.setattr(plan, "service_containers", lambda spec: [f"c-{spec.id}"])
    run.sampler_factory(run.Options(dry_run=False, window_id="w", gpu=1), SYSTEMS["C"])()
    assert made == [(1, ["c-C"])]
