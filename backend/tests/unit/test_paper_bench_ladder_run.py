"""The ladder run: resuming from the files a leg wrote, and the steps a leg runs (dry run)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from paper_bench import ladder_models
from paper_bench import ladder_run
from paper_bench import ladder_systems
from paper_bench import run

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def fixture_models():
    return ladder_models.load_models()


def _leg(fixture_models, suffix):
    models, _ = fixture_models
    return next(leg for leg in ladder_systems.build_legs(models) if leg.id.endswith(suffix))


def _write_leg_results(docs: Path, leg, sets, with_run=True):
    leg_dir = docs / leg.id
    for set_name, datasets in sets.items():
        for dataset in datasets:
            for kind in ladder_run.SCORE_KINDS:
                path = leg_dir / f"scores_{leg.id}_{set_name}_{dataset}_{kind}.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}")
    if with_run:
        (leg_dir / "w1").mkdir(parents=True, exist_ok=True)
        (leg_dir / "w1" / "run-0.json").write_text("{}")


def test_a_leg_with_every_score_file_and_a_run_file_is_done_and_skipped(fixture_models, tmp_path):
    leg = _leg(fixture_models, "tiny-fp16-cuda")
    sets = {"paper_tonight_ami8": ["ami"], "paper_tonight_icsi4": ["icsi"]}
    assert not ladder_run.is_done(leg, tmp_path, sets)
    _write_leg_results(tmp_path, leg, sets)
    assert ladder_run.is_done(leg, tmp_path, sets)
    assert ladder_run.pending([leg], tmp_path, sets) == []


@pytest.mark.parametrize("drop", ["score", "run"])
def test_a_leg_missing_a_score_or_the_run_file_is_run_again(fixture_models, tmp_path, drop):
    leg = _leg(fixture_models, "tiny-fp16-cuda")
    sets = {"paper_tonight_ami8": ["ami"]}
    _write_leg_results(tmp_path, leg, sets)
    if drop == "score":
        next((tmp_path / leg.id).glob("scores_*_diar_words.json")).unlink()
    else:
        next((tmp_path / leg.id).rglob("run-0.json")).unlink()
    assert ladder_run.pending([leg], tmp_path, sets) == [leg]
    assert ladder_run.pending([leg], tmp_path, sets, force=True) == [leg]


def _dry_lines(leg, **opts):
    lines: list[str] = []
    options = run.Options(
        dry_run=True,
        window_id="d",
        sets=("paper_timing_t3",),
        only=("IS1009a",),
        freeze_tag="paper/v080-sut-x",
        **opts,
    )
    assert ladder_run.run_leg(leg, options, lines.append) == 0
    return "\n".join(lines)


def test_the_dry_run_of_a_whisper_leg_sets_the_precision_restarts_the_engine_and_checks(
    fixture_models,
):
    text = _dry_lines(_leg(fixture_models, "tiny-int8-cuda"))
    assert "--asr-family whisper --asr-runtime native --asr-model tiny" in text
    assert "set-precision --model tiny --precision int8" in text
    assert "check-precision --model tiny --precision int8" in text
    restart = "opentr.sh restart-backend --fresh ladder --only ot-engine"
    assert restart in text
    assert "docker restart" not in text and "docker stop" not in text
    order = [
        text.index(s)
        for s in (
            "opentr.sh start dev",
            "set-precision",
            restart,
            "check-precision",
            "benchmark_parallel.py",
        )
    ]
    assert order == sorted(order)


def test_the_dry_run_of_a_parakeet_leg_has_no_precision_steps(fixture_models):
    text = _dry_lines(_leg(fixture_models, "parakeet-tdt-0-6b-v3-fp16-cuda"))
    assert "set-precision" not in text and "restart-backend" not in text
    assert "--asr-family parakeet --asr-runtime scriptrs" in text


def test_a_fast_diarization_leg_starts_its_stack_with_the_overlay(fixture_models):
    text = _dry_lines(_leg(fixture_models, "tiny-fp16-cuda-fast"))
    assert "./opentr.sh start dev --fresh ladder --port-offset 730" in text.replace("'", "")
    assert "--with-fast-diarization" in text
    plain = _dry_lines(_leg(fixture_models, "tiny-fp16-cuda"))
    assert "--with-fast-diarization" not in plain


# ---- the INT8 copies are made once, up front, in the main models root ------------------------


def _int8_legs(fixture_models, *ids):
    models, _ = fixture_models
    return [
        leg
        for leg in ladder_systems.build_legs(models)
        if leg.precision == "int8" and leg.model.engine_id in ids
    ]


def test_an_int8_leg_needs_its_int8_export_in_the_models_root_before_it_starts(
    fixture_models, tmp_path
):
    legs = _int8_legs(fixture_models, "whisper-tiny", "whisper-base")
    assert {leg.model.engine_id for leg in legs} == {"whisper-tiny", "whisper-base"}
    export = tmp_path / "whisper-native" / "whisper-tiny" / "abc123-i8"
    export.mkdir(parents=True)
    (export / "model.safetensors").write_bytes(b"x")
    missing = ladder_run.missing_int8(tmp_path, legs)
    assert missing == ["whisper-base"]


def test_an_empty_export_directory_or_only_the_fp16_export_does_not_count(fixture_models, tmp_path):
    legs = _int8_legs(fixture_models, "whisper-tiny")
    fp16 = tmp_path / "whisper-native" / "whisper-tiny" / "abc123"
    fp16.mkdir(parents=True)
    (fp16 / "model.safetensors").write_bytes(b"x")
    (tmp_path / "whisper-native" / "whisper-tiny" / "abc123-i8").mkdir()
    assert ladder_run.missing_int8(tmp_path, legs) == ["whisper-tiny"]


def test_fp16_and_parakeet_legs_never_need_an_int8_export(fixture_models, tmp_path):
    models, _ = fixture_models
    legs = [leg for leg in ladder_systems.build_legs(models) if leg.precision == "fp16"]
    assert legs
    assert ladder_run.missing_int8(tmp_path, legs) == []


def test_the_models_root_is_the_main_cache_never_a_stack_directory(monkeypatch, tmp_path):
    monkeypatch.delenv("ENGINE_SHARED_MODELS_DIR", raising=False)
    monkeypatch.delenv("MODEL_CACHE_DIR", raising=False)
    assert ladder_run.models_root(None).parts[-2:] == ("models", "engine")
    monkeypatch.setenv("MODEL_CACHE_DIR", str(tmp_path))
    assert ladder_run.models_root(None) == tmp_path / "engine"
    monkeypatch.setenv("ENGINE_SHARED_MODELS_DIR", str(tmp_path / "shared"))
    assert ladder_run.models_root(None) == tmp_path / "shared"
    assert ladder_run.models_root(tmp_path / "x") == tmp_path / "x"
