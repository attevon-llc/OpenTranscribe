"""A benchmark run always uses the engine: the ASR selection and the settings it writes.

Covers ``scripts/bench/bench_parallel/engine_backend.py`` (the selection and the settings it writes).
There is no ``--pipeline-backend`` flag: the Rust engine is the only model runtime.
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


def test_selection_writes_the_engine_families_and_the_user_family(eb):
    sel = eb.Selection("parakeet", "parakeet-tdt-0.6b-v3")
    calls = sel.settings_payloads()
    assert calls["engine"] == (
        "POST",
        "/api/admin/engine-settings/update",
        {"engine_families": ["parakeet"]},
    )
    assert calls["user"] == ("PUT", "/api/user-settings/transcription", {"asr_family": "parakeet"})
    assert sel.record() == {
        "asr_family": "parakeet",
        "asr_model": "parakeet-tdt-0.6b-v3",
        "asr_runtime": "",
    }


def test_external_family_enables_only_external_and_sets_no_user_family(eb):
    calls = eb.Selection("external").settings_payloads()
    assert calls["engine"][2]["engine_families"] == ["external"]
    assert "user" not in calls


def test_the_default_selection_lets_the_engine_route_between_its_families(eb):
    calls = eb.Selection().settings_payloads()
    assert calls["engine"][2] == {"engine_families": ["parakeet", "whisper"]}
    assert calls["user"][2] == {"asr_family": "auto"}


@pytest.mark.parametrize("family", ["", "nonsense", "python"])
def test_an_unknown_family_is_refused(eb, family):
    with pytest.raises(eb.SelectionError):
        eb.Selection(family)


def test_external_with_a_runtime_is_refused(eb):
    with pytest.raises(eb.SelectionError):
        eb.Selection("external", asr_runtime="ct2")


def test_flags_are_passed_through_to_every_benchmark_parallel_run(eb):
    import argparse

    parser = argparse.ArgumentParser()
    eb.add_arguments(parser)
    args = parser.parse_args(["--asr-family", "whisper", "--asr-runtime", "ct2"])
    assert eb.cli_args(args) == ["--asr-family", "whisper", "--asr-runtime", "ct2"]
    assert eb.selection_from(args).record()["asr_runtime"] == "ct2"
    assert eb.cli_args(parser.parse_args([])) == ["--asr-family", "auto"]


def test_there_is_no_pipeline_backend_flag_any_more(eb):
    import argparse

    parser = argparse.ArgumentParser()
    eb.add_arguments(parser)
    with pytest.raises(SystemExit):
        parser.parse_args(["--pipeline-backend", "python"])
