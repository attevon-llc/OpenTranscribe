"""The ladder run: resuming from the files a leg wrote, and the steps a leg runs (dry run)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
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
