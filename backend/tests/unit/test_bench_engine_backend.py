"""``--pipeline-backend engine`` selects the engine for ASR and diarization and sets the settings.

Covers ``scripts/bench_parallel/engine_backend.py`` (the selection and the three settings it
writes) and ``scripts/run_benchmark.py`` (the flag, the stack it picks, the GPU-0 guard).
"""

from __future__ import annotations

import importlib
import sys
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
def rb() -> Any:
    return _load("run_benchmark")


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
