"""The model ladder: systems generated from the engine manifest, the time estimate, resuming."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from paper_bench import collect
from paper_bench import ladder_estimate
from paper_bench import ladder_models
from paper_bench import ladder_systems
from paper_bench import schema

pytestmark = pytest.mark.unit

MANIFEST = """
schema = 1
[sets.diar]
repository = "x/y"
[sets.whisper-tiny-native]
repository = "x/y"
[sets."whisper-tiny.en-native"]
repository = "x/y"
[sets.whisper-crisperwhisper-native]
repository = "x/y"
[sets.parakeet-tdt-0_6b-v3]
repository = "x/y"
[sets.nemotron-speech-streaming-en-0_6b]
repository = "x/y"
[sets.gender]
repository = "x/y"
"""


def _descriptor(catalog_id, engine_id, family, runtime, english_only=False, tier="default"):
    return {
        "catalog_id": catalog_id,
        "engine_id": engine_id,
        "family": family,
        "runtimes": [runtime],
        "english_only": english_only,
        "tier": tier,
    }


DESCRIPTORS = {
    "schema": "ot-engine-models/v1",
    "models": [
        _descriptor("tiny", "whisper-tiny", "whisper", "native", tier="light"),
        _descriptor("tiny.en", "whisper-tiny.en", "whisper", "native", True, "light"),
        _descriptor(
            "nyrahealth/faster_CrisperWhisper",
            "whisper-crisperwhisper",
            "whisper",
            "native",
            tier="restricted",
        ),
        _descriptor("parakeet-tdt-0.6b-v3", "parakeet-tdt-0_6b-v3", "parakeet", "scriptrs"),
        _descriptor("large-v3", "whisper-large-v3", "whisper", "native"),
    ],
}


@pytest.fixture
def fixture_models(tmp_path):
    manifest = tmp_path / "manifest.toml"
    manifest.write_text(MANIFEST, encoding="utf-8")
    descriptors = tmp_path / "models.gen.json"
    descriptors.write_text(json.dumps(DESCRIPTORS), encoding="utf-8")
    return ladder_models.load_models(manifest, descriptors)


def test_the_models_are_the_asr_sets_of_the_manifest_in_its_order(fixture_models):
    models, _ = fixture_models
    assert [m.engine_id for m in models] == [
        "whisper-tiny",
        "whisper-tiny.en",
        "whisper-crisperwhisper",
        "parakeet-tdt-0_6b-v3",
    ]
    assert [m.catalog_id for m in models][2] == "nyrahealth/faster_CrisperWhisper"
    assert models[3].family == "parakeet" and models[3].runtime == "scriptrs"
    assert models[1].english_only is True


def test_a_catalog_model_whose_set_the_manifest_does_not_pin_is_left_out(fixture_models):
    models, _ = fixture_models
    assert "whisper-large-v3" not in {m.engine_id for m in models}


def test_the_streaming_models_are_listed_as_not_runnable_per_job_not_dropped(fixture_models):
    _, unsupported = fixture_models
    assert [u.set_name for u in unsupported] == ["nemotron-speech-streaming-en-0_6b"]
    assert "live" in unsupported[0].reason


def test_an_asr_set_with_no_descriptor_is_an_error_not_a_silent_gap(tmp_path):
    manifest = tmp_path / "manifest.toml"
    manifest.write_text(MANIFEST + '[sets.whisper-ghost-native]\nrepository = "x/y"\n')
    descriptors = tmp_path / "models.gen.json"
    descriptors.write_text(json.dumps(DESCRIPTORS))
    with pytest.raises(ladder_models.LadderError, match="whisper-ghost-native"):
        ladder_models.load_models(manifest, descriptors)


def test_the_precisions_are_what_the_engine_lists_for_the_runtime(fixture_models):
    models, _ = fixture_models
    by_id = {m.engine_id: m for m in models}
    assert by_id["whisper-tiny"].precisions == ("fp16", "int8")
    assert by_id["parakeet-tdt-0_6b-v3"].precisions == ("fp16",)


def test_one_leg_per_model_precision_and_diarization_mode(fixture_models):
    models, _ = fixture_models
    legs = ladder_systems.build_legs(models)
    assert len(legs) == (3 * 2 + 1) * 2
    assert len({leg.id for leg in legs}) == len(legs)
    assert {leg.diar_mode for leg in legs} == {"cuda", "cuda-fast"}


def test_a_leg_id_survives_the_score_file_name_parser(fixture_models, tmp_path):
    models, _ = fixture_models
    legs = ladder_systems.build_legs(models)
    assert legs
    for leg in legs:
        assert "_" not in leg.id
        name = f"scores_{leg.id}_paper_tonight_ami8_ami_diar_words.json"
        assert collect.dataset_of(Path(name)) == (leg.id, "paper_tonight_ami8", "ami", "diar_words")


def test_a_leg_asks_the_engine_for_exactly_its_family_runtime_and_model(fixture_models):
    models, _ = fixture_models
    legs = {leg.id: leg for leg in ladder_systems.build_legs(models)}
    leg = legs["L-whisper-crisperwhisper-int8-cuda"]
    assert leg.spec.bench_flags == (
        "--asr-family",
        "whisper",
        "--asr-runtime",
        "native",
        "--asr-model",
        "nyrahealth/faster_CrisperWhisper",
    )
    assert leg.spec.worktree == "paper-v080"
    parakeet = legs["L-parakeet-tdt-0-6b-v3-fp16-cuda"]
    assert parakeet.spec.bench_flags[:4] == (
        "--asr-family",
        "parakeet",
        "--asr-runtime",
        "scriptrs",
    )


def test_a_leg_records_what_it_is_in_its_run_file_facts(fixture_models):
    models, _ = fixture_models
    leg = next(
        leg for leg in ladder_systems.build_legs(models) if leg.id.endswith("tiny-int8-cuda")
    )
    assert leg.spec.run_facts["precision"] == {"asr": "int8", "diar_mode": "cuda"}
    assert leg.spec.run_facts["models"][0]["catalog_id"] == "tiny"


def test_only_the_default_diarization_mode_is_runnable_until_the_stack_can_pass_the_other(
    fixture_models,
):
    models, _ = fixture_models
    legs = ladder_systems.build_legs(models)
    fast = [leg for leg in legs if leg.diar_mode == "cuda-fast"]
    assert fast and all(leg.blocked and "operator file" in leg.blocked for leg in fast)
    assert all(leg.blocked is None for leg in legs if leg.diar_mode == "cuda")


def test_the_selection_narrows_by_model_precision_and_mode(fixture_models):
    models, _ = fixture_models
    legs = ladder_systems.build_legs(models)
    chosen = ladder_systems.select(legs, models=["tiny"], precisions=["int8"], diar_modes=["cuda"])
    assert [leg.id for leg in chosen] == ["L-whisper-tiny-int8-cuda"]
    with pytest.raises(ladder_models.LadderError, match="no-such"):
        ladder_systems.select(legs, models=["no-such"])


def test_a_ladder_leg_id_validates_in_a_run_file_and_a_stranger_still_does_not(fixture_models):
    models, _ = fixture_models
    leg = ladder_systems.build_legs(models)[0]
    base = {
        "schema": "ot-paper-run/v1",
        "leg": leg.id,
        "window_id": "w",
        "pass": {"index": 0, "kind": "accuracy", "start_utc": "a", "end_utc": "b"},
        "system": {"id": leg.id, "code_commit": "abcdef0123", **leg.spec.run_facts},
        "identity": {"commit": "abcdef0123", "gpu": {"index": 1}},
        "gpu": {"index": 1, "pci_bus_id": "x", "emulated": False},
        "files": [{"recording_id": "r", "duration_s": 1.0, "status": "completed", "wall_s": 0.1}],
        "raw": {"dir": "/r"},
    }
    assert schema.validate_run(base).system.id == leg.id
    base["system"]["id"] = "L"
    with pytest.raises(schema.ValidationError):
        schema.validate_run(base)


# ---- the real manifest -----------------------------------------------------------------------


def test_the_real_manifest_gives_every_whisper_parakeet_and_streaming_set_a_place():
    models, unsupported = ladder_models.load_models()
    ids = {m.engine_id for m in models}
    assert {
        "whisper-tiny",
        "whisper-large-v3-turbo",
        "whisper-distil-large-v3.5",
        "whisper-crisperwhisper",
        "parakeet-tdt-0_6b-v2",
        "parakeet-tdt-0_6b-v3",
        "parakeet-tdt-ctc-110m",
    } <= ids
    assert {u.set_name for u in unsupported} == {
        "nemotron-speech-streaming-en-0_6b",
        "nemotron-3_5-asr-streaming-0_6b",
    }
    legs = ladder_systems.build_legs(models)
    assert len({leg.id for leg in legs}) == len(legs)


# ---- the estimate ----------------------------------------------------------------------------


def _leg(fixture_models, suffix):
    models, _ = fixture_models
    return next(leg for leg in ladder_systems.build_legs(models) if leg.id.endswith(suffix))


def test_the_estimate_prefers_a_recorded_speed_then_a_table_then_the_anchor_then_an_assumption(
    fixture_models,
):
    leg = _leg(fixture_models, "tiny-fp16-cuda")
    audio_s = 3600.0
    recorded = ladder_estimate.estimate_leg(
        leg, audio_s, recorded={leg.id: 400.0}, table={"tiny": 50.0}
    )
    assert (recorded.asr_rtfx, recorded.source) == (400.0, "recorded")
    tabled = ladder_estimate.estimate_leg(leg, audio_s, recorded={}, table={"tiny:fp16": 300.0})
    assert (tabled.asr_rtfx, tabled.source) == (300.0, "table")
    by_model = ladder_estimate.estimate_leg(leg, audio_s, recorded={}, table={"tiny": 250.0})
    assert by_model.asr_rtfx == 250.0
    assumed = ladder_estimate.estimate_leg(leg, audio_s, recorded={}, table={})
    assert (assumed.asr_rtfx, assumed.source) == (ladder_estimate.ASSUMED_ASR_RTFX, "assumed")


def test_the_estimate_adds_diarization_and_the_per_leg_overhead(fixture_models):
    leg = _leg(fixture_models, "tiny-fp16-cuda")
    est = ladder_estimate.estimate_leg(leg, 7200.0, recorded={leg.id: 100.0}, table={})
    expected_run = 7200.0 / 100.0 + 7200.0 / ladder_estimate.DIAR_RTFX
    assert est.run_s == pytest.approx(expected_run)
    assert est.total_s == pytest.approx(expected_run + ladder_estimate.LEG_OVERHEAD_S)


def test_the_cited_anchor_is_used_for_the_default_model_it_was_measured_on():
    assert ladder_estimate.ANCHORS["large-v3-turbo:fp16"] == pytest.approx(224.3)
    assert (
        ladder_estimate.ANCHORS["large-v3-turbo:int8"]
        > ladder_estimate.ANCHORS["large-v3-turbo:fp16"]
    )


def test_the_total_counts_runnable_legs_only_and_names_the_blocked_ones(fixture_models):
    models, _ = fixture_models
    legs = ladder_systems.build_legs(models)
    plan = ladder_estimate.estimate_ladder(legs, 3600.0, recorded={}, table={})
    runnable = [leg for leg in legs if leg.blocked is None]
    assert len(plan.legs) == len(runnable)
    assert plan.total_s == pytest.approx(sum(e.total_s for e in plan.legs))
    assert plan.blocked == [leg.id for leg in legs if leg.blocked]
