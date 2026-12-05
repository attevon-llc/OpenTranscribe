"""``--pipeline-backend engine`` selects the engine for ASR and diarization and sets the settings.

Covers ``scripts/bench_parallel/engine_backend.py`` (the selection and the three settings it
writes) and ``scripts/run_benchmark.py`` (the flag, the stack it picks, the GPU-0 guard).
"""

from __future__ import annotations

import importlib
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

pytestmark = pytest.mark.unit

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"


def _load(name: str) -> ModuleType:
    sys.path.insert(0, str(_SCRIPTS))
    try:
        return importlib.import_module(name)
    finally:
        sys.path.remove(str(_SCRIPTS))


@pytest.fixture
def eb() -> Any:
    return _load("bench_parallel.engine_backend")


@pytest.fixture
def rb() -> Iterator[Any]:
    module: Any = _load("run_benchmark")
    saved = module.DIAR_ENGINE
    yield module
    module.DIAR_ENGINE = saved


def test_engine_selection_writes_the_three_settings(eb):
    sel = eb.Selection("engine", "parakeet", "parakeet-tdt-0.6b-v3")
    calls = sel.settings_payloads()
    assert calls["engine"] == (
        "POST",
        "/api/admin/engine-settings/update",
        {"pipeline_backend": "engine", "engine_families": ["parakeet"]},
    )
    assert calls["user"] == ("PUT", "/api/user-settings/transcription", {"asr_family": "parakeet"})
    assert sel.record()["asr_model"] == "parakeet-tdt-0.6b-v3"


def test_external_family_enables_only_external_and_sets_no_user_family(eb):
    calls = eb.Selection("engine", "external").settings_payloads()
    assert calls["engine"][2]["engine_families"] == ["external"]
    assert "user" not in calls


def test_python_backend_clears_the_engine_families(eb):
    calls = eb.Selection("python").settings_payloads()
    assert calls["engine"][2] == {"pipeline_backend": "python", "engine_families": []}


@pytest.mark.parametrize(
    "args",
    [
        ("engine", ""),  # engine without a family
        ("engine", "nonsense"),
        ("python", "whisper"),  # a family without the engine
        ("elsewhere", ""),
    ],
)
def test_bad_combinations_are_refused(eb, args):
    with pytest.raises(eb.SelectionError):
        eb.Selection(*args)


def test_engine_flag_implies_the_engine_as_diarization_engine(rb):
    assert rb.DIAR_ENGINE == "sidecar"
    rb.select_pipeline("engine")
    assert rb.DIAR_ENGINE == "engine"
    files, _ = rb.files_and_profile("solo")
    assert "docker-compose.engine.yml" in files
    assert "docker-compose.diar-native.yml" not in files


def test_python_flag_leaves_the_sidecar_selected(rb):
    rb.select_pipeline("python")
    assert rb.DIAR_ENGINE == "sidecar"


def test_flags_are_passed_through_to_every_benchmark_parallel_run(eb):
    import argparse

    parser = argparse.ArgumentParser()
    eb.add_arguments(parser)
    args = parser.parse_args(
        ["--pipeline-backend", "engine", "--asr-family", "whisper", "--asr-runtime", "ct2"]
    )
    assert eb.cli_args(args) == [
        "--pipeline-backend", "engine", "--asr-family", "whisper", "--asr-runtime", "ct2",
    ]  # fmt: skip
    assert eb.selection_from(args).record()["asr_runtime"] == "ct2"
    assert eb.cli_args(parser.parse_args([])) == []


def test_engine_phases_never_reserve_gpu_zero_and_carry_the_engine_device(rb):
    rb.select_pipeline("engine")
    phases = [p for p in rb.PHASES if p.default_run]
    assert phases, "no default phase left, so this test would assert nothing"
    for phase in phases:
        env = rb.phase_env(phase, 1, 1, 1)
        assert "ENGINE_GPU_DEVICE_ID" in env, phase.name
        assert 0 not in rb.phase_devices(phase, 1), phase.name
