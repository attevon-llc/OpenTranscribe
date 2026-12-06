"""``scripts/run_benchmark.py`` must never reserve a forbidden GPU, and must bench the real stack.

GPU 0 on this workstation runs unrelated work. Before this guard the ``a6000_solo``,
``dual_gpu_scale``, ``gpu_split`` and ``duration_curve`` phases targeted it, and every phase's
redaction worker inherited ``REDACTION_GPU_DEVICE_ID``'s default of ``0``, so even ``ti_solo``
reserved it (the redaction worker reserves no card at all since v0.8.0). The device set of a phase is derived from ``phase_env()``'s output, the same env
compose interpolates, so a card that is reserved cannot be missing from the check.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
_PLAIN_CONCS = (1, 2, 8)


@pytest.fixture
def rb() -> ModuleType:
    sys.path.insert(0, str(_SCRIPTS))
    try:
        return importlib.import_module("run_benchmark")
    finally:
        sys.path.remove(str(_SCRIPTS))


def _phase(rb: ModuleType, name: str):
    (phase,) = [p for p in rb.PHASES if p.name == name]
    return phase


def test_no_default_phase_touches_forbidden_gpu(rb):
    default_phases = [p for p in rb.PHASES if p.default_run]
    assert default_phases, "no default phase left, so this test would assert nothing"
    for phase in default_phases:
        for conc in _PLAIN_CONCS:
            devices = rb.phase_devices(phase, conc)
            assert devices, f"{phase.name} reserves no device at all"
            assert not devices & {0}, f"{phase.name} (conc={conc}) reserves GPU 0: {devices}"


def test_no_phase_at_all_touches_gpu_zero(rb):
    assert rb.PHASES
    reserved = {p.name: rb.phase_devices(p, 1) for p in rb.PHASES}
    assert all(0 not in devices for devices in reserved.values()), reserved


def test_dual_a6000_phase_is_gone(rb):
    assert "dual_a6000" not in {p.name for p in rb.PHASES}


def test_non_default_phases_are_the_gpu2_ones(rb):
    assert {p.name for p in rb.PHASES if not p.default_run} == {
        "a6000_solo",
        "dual_gpu_scale",
        "gpu_split",
    }


def test_the_engine_follows_the_phase_and_redaction_reserves_no_card(rb):
    env = rb.phase_env(_phase(rb, "ti_solo"), 1, 0, 0)
    assert env["GPU_DEVICE_ID"] == env["ENGINE_GPU_DEVICE_ID"] == "1"
    assert "DIAR_NATIVE_GPU" not in env
    assert "REDACTION_GPU_DEVICE_ID" not in env


def test_gpu_split_engine_uses_the_diarize_card(rb):
    env = rb.phase_env(_phase(rb, "gpu_split"), 1, 2, 2)
    assert env["GPU_TRANSCRIBE_DEVICE_ID"] == "2"
    assert env["GPU_DIARIZE_DEVICE_ID"] == "1"
    assert env["ENGINE_GPU_DEVICE_ID"] == "1"
    assert rb.phase_devices(_phase(rb, "gpu_split"), 1) == {1, 2}


def test_gpu_scale_devices(rb):
    assert rb.phase_devices(_phase(rb, "dual_gpu_scale"), 1) == {1, 2}


def test_main_refuses_forbidden_phase(rb, monkeypatch):
    monkeypatch.setattr(rb, "FORBIDDEN_GPUS", frozenset({1}))

    def _no_compose(*_a, **_k):
        raise AssertionError("compose() was called before the forbidden-GPU check")

    monkeypatch.setattr(rb, "compose", _no_compose)
    monkeypatch.setattr(sys, "argv", ["run_benchmark.py", "--phases", "ti_solo", "--smoke"])
    with pytest.raises(SystemExit) as exc:
        rb.main()
    assert exc.value.code == 2


def test_forbidden_gpus_default_and_env(rb, monkeypatch):
    assert rb.forbidden_gpus_from_env({}) == frozenset({0})
    assert rb.forbidden_gpus_from_env({"OT_FORBIDDEN_GPUS": "0,3"}) == frozenset({0, 3})


def test_gpu_override_moves_a_solo_phase_and_is_validated(rb, monkeypatch):
    moved = rb.with_gpu_override(_phase(rb, "ti_solo"), 2)
    assert rb.phase_devices(moved, 1) == {2}
    with pytest.raises(SystemExit) as exc:
        rb.check_forbidden([rb.with_gpu_override(_phase(rb, "ti_solo"), 0)])
    assert exc.value.code == 2
    with pytest.raises(SystemExit):
        rb.with_gpu_override(_phase(rb, "gpu_split"), 2)


_BENCH_SETS = ("BASE_FILES", "GPU_SCALE_FILES", "GPU_SPLIT_FILES", "ALL_FILES")


def test_bench_stacks_run_the_engine_and_name_no_sidecar_or_engine_overlay(rb):
    for name in _BENCH_SETS:
        files = getattr(rb, name)
        assert not [f for f in files if "diar-native" in f], name
        assert "docker-compose.engine.yml" not in files, name
        assert files[-1] == "docker-compose.engine-gpu.yml", name
        assert files.index("docker-compose.engine-gpu.yml") > max(
            i for i, f in enumerate(files) if "bench" in f
        ), name
    assert not hasattr(rb, "DIAR_ENGINE")
    assert not hasattr(rb, "diar_engine_from_env")


def test_every_phase_env_names_the_models_dir(rb):
    envs = {p.name: rb.phase_env(p, 1, 1, 1) for p in rb.PHASES}
    assert envs
    assert all(e["DIAR_NATIVE_MODELS_DIR"] for e in envs.values()), envs


def test_models_dir_explicit_value_wins(rb, tmp_path):
    assert rb.resolve_diar_native_models_dir({"DIAR_NATIVE_MODELS_DIR": "/x/y"}, tmp_path) == "/x/y"


def test_models_dir_uses_populated_standard_location(rb, tmp_path):
    (tmp_path / "cache" / "diar-native").mkdir(parents=True)
    (tmp_path / "cache" / "diar-native" / "segmentation-3.0.onnx").write_text("x")
    env = {"MODEL_CACHE_DIR": str(tmp_path / "cache"), "DIAR_NATIVE_LEGACY_MODELS_DIR": "/legacy"}
    assert rb.resolve_diar_native_models_dir(env, tmp_path) == str(
        tmp_path / "cache" / "diar-native"
    )


def test_models_dir_skips_an_empty_standard_dir_for_the_legacy_one(rb, tmp_path):
    (tmp_path / "cache" / "diar-native").mkdir(parents=True)
    (tmp_path / "cache" / "diar-native" / ".provision.lock").write_text("")
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    env = {"MODEL_CACHE_DIR": str(tmp_path / "cache"), "DIAR_NATIVE_LEGACY_MODELS_DIR": str(legacy)}
    assert rb.resolve_diar_native_models_dir(env, tmp_path) == str(legacy)


def test_models_dir_falls_back_to_the_standard_path_when_nothing_exists(rb, tmp_path):
    assert rb.resolve_diar_native_models_dir({}, tmp_path) == "./models/diar-native"


def test_a_fallback_level_makes_main_exit_nonzero(rb, monkeypatch):
    monkeypatch.setattr(rb, "FALLBACK_LEVELS", ["ti_solo_conc1"])
    with pytest.raises(SystemExit) as exc:
        rb.exit_on_fallback()
    assert exc.value.code == 1
    monkeypatch.setattr(rb, "FALLBACK_LEVELS", [])
    rb.exit_on_fallback()


# ---- the engine is the bench's only diarization path ------------------------------------------


def test_phase_env_carries_the_engine_card_and_secret_and_no_sidecar_keys(rb):
    phase = _phase(rb, "ti_solo")
    env = rb.phase_env(phase, 1, 0, 0)
    assert env["ENGINE_GPU_DEVICE_ID"] == env["GPU_DEVICE_ID"] == "1"
    assert env["OT_ENGINE_SECRET_FILE"]
    assert "ENGINE_GPU_DEVICE_ID" in rb._DEVICE_ENV_KEYS
    assert not [k for k in env if k in ("DIAR_NATIVE_GPU", "DIAR_NATIVE_IMAGE")]


def test_no_default_phase_puts_the_engine_on_a_forbidden_gpu(rb):
    for phase in (p for p in rb.PHASES if p.default_run):
        env = rb.phase_env(phase, 1, 1, 1)
        assert int(env["ENGINE_GPU_DEVICE_ID"]) not in {0}, phase.name
        assert not rb.phase_devices(phase) & {0}, phase.name
    with pytest.raises(SystemExit) as exc:
        rb.check_forbidden([rb.with_gpu_override(_phase(rb, "ti_solo"), 0)])
    assert exc.value.code == 2


def test_provenance_expects_the_engine_provider_and_fails_every_other(rb):
    assert rb.provenance_verdict([["ot-engine/speakrs"], ["ot-engine/speakrs"]]) == "yes"
    assert rb.provenance_verdict([["native"], ["native"]]) == "fallback", (
        "the retired sidecar is not the engine"
    )
    assert rb.provenance_verdict([["ot-engine/speakrs"], ["pyannote"]]) == "fallback"
    assert rb.provenance_verdict([["ot-engine/speakrs"], [""]]) == "fallback"
    assert rb.provenance_verdict([]) == "fallback"


def test_the_audio_ladder_comes_from_the_main_checkout_not_the_worktree(rb: ModuleType) -> None:
    """``benchmark/`` is git-ignored, so a worktree has no ``test_audio``; the main checkout does."""
    main = rb.main_checkout(rb.REPO)
    assert (main / ".git").is_dir(), "the main checkout owns the real .git directory"
    assert main / "benchmark" / "test_audio" == rb.AUDIO_DIR
