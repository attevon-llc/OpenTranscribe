"""Scoring the vendor-turn experiment (SX-4): matching, the multi-voice check, assignment, E-5, E-6.

Every vector is a seeded placeholder and every bank is a tiny one under tmp_path; nothing here reads
the real bank or any dataset. The speed experiments design notes.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from parity.schema import Hypothesis
from parity.schema import HypWord
from parity.schema import Reference
from parity.schema import RefWord
from parity.schema import Turn
from speaker_bank import keys
from speaker_bank import store
from speaker_bank.catalog import Recording
from speaker_bank.paths import MissingKeyDataError
from vendor_sim import assign
from vendor_sim import fallback
from vendor_sim import matching
from vendor_sim import multivoice
from vendor_sim import rows_bank
from vendor_sim import rows_text
from vendor_sim import score
from vendor_sim import transcript
from vendor_sim.model import Participant
from vendor_sim.model import Timeline
from vendor_sim.multivoice import Rule
from vendor_sim.multivoice import Sample
from vendor_sim.transcript import OurTurn

DIM = 256


def _unit(rng: np.random.Generator, n: int = 1) -> np.ndarray:
    raw = rng.normal(size=(n, DIM))
    return np.asarray(raw / np.linalg.norm(raw, axis=1, keepdims=True), dtype=np.float64)


def _near(rng: np.random.Generator, center: np.ndarray, n: int, noise: float = 0.15) -> np.ndarray:
    raw = center + noise * rng.normal(size=(n, DIM)) / np.sqrt(DIM)
    return np.asarray(raw / np.linalg.norm(raw, axis=1, keepdims=True), dtype=np.float64)


# -- vendor speaker to our speaker ----------------------------------------------------------------


def test_assignment_matches_a_hand_solved_matrix() -> None:
    # overlap seconds: V1 shares 5 with O1 and 4 with O2; V2 shares 4 with O1 and 0 with O2.
    # greedy takes V1-O1 (5) then V2-O2 (0) = 5; the optimum V1-O2 + V2-O1 = 8.
    vendor = {"V1": [(0.0, 9.0)], "V2": [(20.0, 24.0)]}
    ours = {"O1": [(0.0, 5.0), (20.0, 24.0)], "O2": [(5.0, 9.0)]}
    out = assign.assign(vendor, ours)
    assert out["V1"]["speaker"] == "O2" and out["V2"]["speaker"] == "O1"
    assert out["V1"]["overlap_s"] + out["V2"]["overlap_s"] == pytest.approx(8.0)


def test_a_vendor_name_is_suggested_only_when_the_speaker_holds_enough_of_it() -> None:
    vendor = {"V1": [(0.0, 10.0)], "V2": [(20.0, 30.0)]}
    ours = {"O1": [(0.0, 10.0)], "O2": [(20.0, 24.0)], "O3": [(24.0, 30.0)]}
    out = assign.assign(vendor, ours)
    assert out["V1"]["suggest"] is True
    assert out["V2"]["speaker"] == "O3" and out["V2"]["purity"] == pytest.approx(0.6)
    assert out["V2"]["suggest"] is True
    assert not assign.assign({"V": [(0.0, 10.0)]}, {"O1": [(0.0, 5.0)], "O2": [(5.0, 10.0)]})["V"][
        "suggest"
    ]


def test_more_vendor_participants_than_speakers_leaves_some_unassigned() -> None:
    out = assign.assign({"V1": [(0.0, 5.0)], "V2": [(6.0, 9.0)]}, {"O1": [(0.0, 9.0)]})
    assert len(out) == 1


def test_the_offset_estimator_recovers_a_planted_shift() -> None:
    rng = np.random.default_rng(7)
    cuts = np.sort(rng.uniform(0, 300, size=80))
    vendor = [(float(a), float(a) + 1.5) for a in cuts[::2]]
    ours = [(a + 1.3, b + 1.3) for a, b in vendor]
    found = assign.estimate_offset(vendor, ours)
    assert found["offset_s"] == pytest.approx(1.3, abs=0.05)
    assert found["flag"] is False
    behind = assign.estimate_offset(ours, vendor)
    assert behind["offset_s"] == pytest.approx(-1.3, abs=0.05)
    far = assign.estimate_offset(vendor, [(a + 3.0, b + 3.0) for a, b in vendor])
    assert far["flag"] is True


# -- the multi-voice check --------------------------------------------------------------------------


def _probes(rng: np.random.Generator, voices: int, n: int = 10) -> np.ndarray:
    centers = _unit(rng, voices)
    return np.concatenate([_near(rng, centers[i % voices], 1) for i in range(n)])


def test_statistics_need_four_probes() -> None:
    rng = np.random.default_rng(1)
    assert multivoice.probe_stats(_probes(rng, 1, n=3)) is None
    assert set(multivoice.probe_stats(_probes(rng, 1, n=4)) or {}) == {"spread", "min_pair", "gap"}


def test_two_voices_read_higher_on_every_statistic_than_one() -> None:
    rng = np.random.default_rng(2)
    one = multivoice.probe_stats(_probes(rng, 1))
    two = multivoice.probe_stats(_probes(rng, 2))
    assert one is not None and two is not None
    assert two["spread"] > one["spread"] + 0.3
    assert two["min_pair"] < one["min_pair"] - 0.3
    assert two["gap"] > one["gap"] + 0.3


def _planted(rng: np.random.Generator, recordings: int = 4) -> list[Sample]:
    out = []
    for r in range(recordings):
        for who in range(3):
            out.append(
                Sample(f"R{r}", f"P{who}", False, multivoice.probe_stats(_probes(rng, 1)), 0.9)
            )
        out.append(Sample(f"R{r}", "ROOM", True, multivoice.probe_stats(_probes(rng, 2)), 0.5))
    return out


@pytest.mark.parametrize("stat", ["spread", "min_pair", "gap", "quality"])
def test_the_chosen_rule_flags_the_planted_device_and_not_a_single_voice(stat: str) -> None:
    samples = _planted(np.random.default_rng(3))
    rule = multivoice.choose_rule(samples, stat)
    assert rule is not None and np.isfinite(rule.threshold)
    rates = multivoice.evaluate(samples, rule)
    assert rates["tpr"] == 1.0 and rates["fpr"] == 0.0
    assert multivoice.flagged(next(s for s in samples if s.multi), rule)
    assert not multivoice.flagged(next(s for s in samples if not s.multi), rule)


def test_a_rule_that_flags_nothing_is_not_chosen() -> None:
    samples = _planted(np.random.default_rng(4))
    never = Rule("spread", float("inf"))
    assert (
        multivoice.evaluate(samples, never)["tpr"] == 0.0
    )  # what a threshold that flags nothing scores
    chosen = multivoice.choose_rule(samples, "spread")
    assert chosen is not None and multivoice.evaluate(samples, chosen)["tpr"] == 1.0


def test_a_participant_that_cannot_be_told_is_flagged_and_left_out_of_the_roc() -> None:
    samples = _planted(np.random.default_rng(5))
    unknown = Sample("R9", "SHORT", False, None, None)
    rule = multivoice.choose_rule([*samples, unknown], "spread")
    assert rule is not None
    assert multivoice.flagged(unknown, rule)
    rates = multivoice.evaluate([*samples, unknown], rule)
    assert rates["cannot_tell_neg"] == 1 and rates["n_neg"] == 12
    assert multivoice.roc(samples, "spread") == multivoice.roc([*samples, unknown], "spread")


def test_roc_needs_both_classes_and_leave_one_out_scores_a_held_out_recording() -> None:
    samples = _planted(np.random.default_rng(6))
    assert multivoice.roc([s for s in samples if not s.multi], "gap") is None
    held = multivoice.cross_validate(samples, "gap")
    assert held["tpr"] == 1.0 and held["fpr"] == 0.0 and held["n_pos"] == 4 and held["n_neg"] == 12


# -- matching and seconds of speech -----------------------------------------------------------------


def test_repool_spends_at_least_the_seconds_asked_and_is_seeded() -> None:
    rng = np.random.default_rng(0)
    vectors, speech = _unit(rng, 6), [3.0, 4.0, 2.0, 6.0, 1.0, 5.0]
    first = matching.repool(vectors, speech, 10.0, np.random.default_rng(9))
    again = matching.repool(vectors, speech, 10.0, np.random.default_rng(9))
    assert first is not None and again is not None
    assert first[1] >= 10.0 and np.allclose(first[0], again[0])
    assert float(np.linalg.norm(first[0])) == pytest.approx(1.0)
    assert matching.repool(vectors, speech, 22.0, np.random.default_rng(9)) is None  # 21 s in all


def test_a_longer_target_never_uses_less_speech() -> None:
    rng = np.random.default_rng(0)
    vectors, speech = _unit(rng, 8), [4.0] * 8
    used = [
        matching.repool(vectors, speech, s, np.random.default_rng(1))[1] for s in (2, 5, 10, 20)
    ]
    assert used == sorted(used) and used[0] < used[-1]


def test_the_curve_reads_accuracy_against_seconds_and_names_the_smallest_without_loss() -> None:
    rng = np.random.default_rng(11)
    people = {f"ami:P{i}": _unit(rng)[0] for i in range(3)}
    turns, enrol = {}, {}
    for rec in ("ami:R1", "ami:R2", "ami:R3"):
        for who, center in people.items():
            turns[(rec, who)] = (_near(rng, center, 12), [4.0] * 12)
            enrol[(rec, who)] = center
    curve = matching.seconds_curve(turns, enrol, [2.0, 10.0, 40.0], draws=3, seed=1)
    assert curve[40.0]["queries"] == 27 and curve[40.0]["top1"] == 1.0
    assert curve[2.0]["speech_used_mean_s"] < curve[40.0]["speech_used_mean_s"]
    assert matching.smallest_without_loss(curve) == 2.0
    worse = {
        2.0: {"queries": 9, "top1": 0.9},
        10.0: {"queries": 9, "top1": 0.97},
        40.0: {"queries": 9, "top1": 0.97},
    }
    assert matching.smallest_without_loss(worse) == 10.0


def test_profiles_leave_the_held_out_recording_out() -> None:
    a, b = np.array([1.0, 0.0]), np.array([0.0, 1.0])
    vectors = {("R1", "P"): a, ("R2", "P"): b, ("R2", "Q"): a}
    assert set(matching.profiles(vectors, "R1")) == {"P", "Q"}
    assert np.allclose(matching.profiles(vectors, "R2")["P"], a)
    match = matching.top1({"P": a, "Q": b}, np.array([0.9, 0.1]) / np.linalg.norm([0.9, 0.1]))
    assert match is not None and match.participant == "P" and match.band == "HIGH"


# -- E-5 and E-6 --------------------------------------------------------------------------------------


def _timeline() -> Timeline:
    return Timeline(
        "R",
        "ami",
        40.0,
        "room:A+B",
        1,
        "0" * 64,
        (
            Participant("ami:A", ("ami:A", "ami:B"), ((0.0, 10.0), (20.0, 30.0))),
            Participant("ami:C", ("ami:C",), ((10.0, 20.0),)),
        ),
    )


def test_the_fallback_keeps_vendor_turns_outside_the_flagged_region() -> None:
    flagged, region = fallback.flagged_region(_timeline())
    assert flagged == ["ami:A"] and region == [(0.0, 10.0), (20.0, 30.0)]
    ours = [("S0", 0.0, 4.0), ("S1", 4.0, 12.0), ("S1", 18.0, 30.0)]
    hybrid = fallback.hybrid_turns(_timeline(), ours)
    assert ("vendor:ami:C", 10.0, 20.0) in hybrid
    assert ("ours:S1", 4.0, 10.0) in hybrid and ("ours:S1", 20.0, 30.0) in hybrid
    assert all(label.startswith(("vendor:ami:C", "ours:")) for label, _, _ in hybrid)
    assert not any(a < 10.0 < b and label.startswith("ours:") for label, a, b in hybrid)


def test_a_perfect_fallback_has_no_error_and_a_wrong_one_is_seen() -> None:
    from pyannote.core import Annotation
    from pyannote.core import Segment

    reference = Annotation()
    for i, (label, a, b) in enumerate([("A", 0.0, 10.0), ("B", 10.0, 20.0), ("A", 20.0, 30.0)]):
        reference[Segment(a, b), i] = label
    region = [(0.0, 10.0), (20.0, 30.0)]
    good = [("x", 0.0, 10.0), ("y", 10.0, 20.0), ("x", 20.0, 30.0)]
    parts = fallback.region_components(reference, good, region)
    assert fallback.der(parts) == 0.0 and parts["total"] == pytest.approx(19.5)  # the 0.25 collar
    bad = [("x", 0.0, 10.0), ("y", 20.0, 30.0)]
    assert fallback.der(fallback.region_components(reference, bad, region)) == pytest.approx(0.5)


def _words() -> list[dict]:
    return [
        {"word": "alpha", "start": 0.5, "end": 1.0},
        {"word": "beta", "start": 1.2, "end": 1.8},
        {"word": "gamma", "start": 10.5, "end": 11.0},
        {"word": "delta", "start": 11.2, "end": 11.8},
    ]


def test_words_take_the_speaker_of_the_turn_they_sit_in() -> None:
    turns = [OurTurn(0.0, 5.0, "S0"), OurTurn(10.0, 15.0, "S1")]
    assert transcript.assign_words(_words(), turns) == ["S0", "S0", "S1", "S1"]


def test_a_word_in_a_gap_takes_the_nearest_turn() -> None:
    turns = [OurTurn(0.0, 1.0, "S0"), OurTurn(9.0, 12.0, "S1")]
    assert transcript.assign_words([{"word": "x", "start": 7.0, "end": 7.4}], turns) == ["S1"]


def test_a_cue_goes_whole_to_its_dominant_speaker() -> None:
    cue = {"start": 0.0, "end": 10.0, "text": "one two three four five six"}
    turns = [OurTurn(0.0, 8.0, "S0"), OurTurn(8.0, 10.0, "S1")]
    assert {w["speaker"] for w in transcript.cue_words([cue], turns)} == {"S0"}


def test_a_cue_below_the_share_is_split_at_our_turn_boundary_by_characters() -> None:
    cue = {"start": 0.0, "end": 10.0, "text": "aaaa bbbb cccc dddd"}
    turns = [OurTurn(0.0, 5.0, "S0"), OurTurn(5.0, 10.0, "S1")]
    placed = transcript.cue_words([cue], turns)
    assert [w["speaker"] for w in placed] == ["S0", "S0", "S1", "S1"]
    assert all(w["timing"] == "interpolated" for w in placed)
    assert placed[1]["end"] == pytest.approx(5.0)


def _pair(wrong: bool) -> dict[str, tuple[Reference, Hypothesis]]:
    ref_words = tuple(
        RefWord(w["word"], w["start"], w["end"], "A" if i < 2 else "B")
        for i, w in enumerate(_words())
    )
    ref = Reference("R", "ami", ref_words, "r.rttm", (0.0, 20.0))
    turns = [Turn(0.0, 5.0, "S1" if wrong else "S0"), Turn(10.0, 15.0, "S1")]
    return {"R": (ref, Hypothesis("R", "v070", (), tuple(turns), 20.0))}


def _pipeline(speakers: list[str], drop: int | None = None) -> dict[str, Hypothesis]:
    """Our own pipeline's words for the same four words, with ``speakers`` and one optionally missing."""
    words = [
        HypWord(w["word"], w["start"], w["end"], speakers[i])
        for i, w in enumerate(_words())
        if i != drop
    ]
    return {"R": Hypothesis("R", "v070-app", tuple(words), (), 20.0)}


def test_word_assignment_scores_zero_when_our_turns_agree_with_the_reference() -> None:
    agg, per, regions = rows_text.row_e6(
        _pair(wrong=False), "word", None, _pipeline(["P0", "P0", "P1", "P1"])
    )
    assert agg["wer"]["value"] == 0.0 and agg["wser"]["value"] == 0.0
    assert agg["inventory_wser"]["value"] == 0.0 and agg["pipeline_wser"]["value"] == 0.0
    assert agg["inventory_wser_minus_pipeline"]["value"] == 0.0
    assert set(per) == {"R"} and regions["R"] == (0.0, 20.0)


def test_word_assignment_sees_a_turn_that_merges_two_speakers() -> None:
    agg, _, _ = rows_text.row_e6(_pair(wrong=True), "word", None, None)
    assert agg["wer"]["value"] == 0.0
    assert agg["wser"]["value"] > 0.0
    assert "inventory_wser" not in agg


def test_the_comparison_with_the_pipeline_reads_both_on_the_words_the_pipeline_matched() -> None:
    # the pipeline leaves out the first word and mislabels another; we are right on all four
    agg, _, _ = rows_text.row_e6(
        _pair(wrong=False), "word", None, _pipeline(["P0", "P1", "P1", "P1"], drop=0)
    )
    assert agg["wser"]["n"] == 4
    assert agg["inventory_wser"]["n"] == agg["pipeline_wser"]["n"] == 3
    assert agg["pipeline_wser"]["value"] == pytest.approx(1 / 3)
    assert agg["inventory_wser"]["value"] == 0.0
    assert agg["inventory_wser_minus_pipeline"]["value"] == pytest.approx(-1 / 3)


def test_hypothesis_words_keep_the_reference_text() -> None:
    ref, hyp = _pair(wrong=False)["R"]
    assert rows_text._word_hypothesis(ref, hyp)[1].words == tuple(
        HypWord(w["word"], w["start"], w["end"], s)
        for w, s in zip(_words(), ["S0", "S0", "S1", "S1"], strict=True)
    )


# -- the bank: vendor-sim keys ------------------------------------------------------------------------

REPO = "pyannote/speaker-diarization-community-1"


def _identity(producer: str, policy: str, segmentation: dict) -> dict:
    return {
        "producer": producer,
        "kind": "speaker",
        "embedding_model": keys.model_ref(
            "wespeaker", f"{REPO}/embedding", "r1", {"w.bin": "a" * 64}
        ),
        "segmentation": segmentation,
        "policy": keys.make_policy(policy, normalisation="l2", math="fp32", execution="cpu"),
    }


def _recording(rid: str) -> Recording:
    return Recording("ami", rid, "test", Path("x.wav"), "f" * 64, 100.0, Path("x.rttm"))


def _publish(
    layout: store.Layout,
    doc: dict,
    rid: str,
    vectors: np.ndarray,
    quality: np.ndarray,
    rows: list[dict],
    kind: str = "speaker",
) -> None:
    store.publish(layout, layout.key_json(doc["key_id"]), store.dump_json(doc))
    meta = store.rows_schema_header(doc["key_id"])
    full = [
        {
            "kind": kind,
            "key_id": doc["key_id"],
            "dataset": "ami",
            "split": "test",
            "recording_id": rid,
            "recording_sha256": "f" * 64,
            "row": i,
            **row,
        }
        for i, row in enumerate(rows)
    ]
    tensors = {"vectors": vectors.astype(np.float32), "quality": quality.astype(np.float32)}
    store.publish(
        layout,
        layout.recording_file(doc["key_id"], "ami", rid, "safetensors"),
        store.tensors_bytes(tensors, meta),
    )
    store.publish(
        layout,
        layout.recording_file(doc["key_id"], "ami", rid, "rows.jsonl"),
        store.dump_jsonl(full),
    )


def _vendor_key(
    layout: store.Layout,
    recipe: str,
    recordings: list[str],
    rng: np.random.Generator,
    room: bool,
    people: list[np.ndarray] | None = None,
) -> str:
    doc = keys.key_document(
        _identity("rust-embed", "speaker_embed", {"kind": "vendor-sim", "recipe": recipe}),
        stages_available=["vectors"],
        provenance={},
    )
    for rid in recordings:
        vectors, quality, rows = [], [], []
        for who in range(3):
            center = people[who] if people else _unit(rng)[0]
            shared = room and who == 0
            second = _unit(rng)[0]
            vectors.append(_near(rng, center, 1)[0])
            quality.append(0.5 if shared else 0.9)
            rows.append(
                {
                    "item_kind": "voiceprint",
                    "participant_id": f"ami:P{who}",
                    "n_members": 2 if shared else 1,
                    "speech_s": 30.0,
                }
            )
            for j in range(8):
                vectors.append(_near(rng, second if shared and j % 2 else center, 1)[0])
                quality.append(1.0)
                rows.append(
                    {
                        "item_kind": "probe",
                        "participant_id": f"ami:P{who}",
                        "n_members": 2 if shared else 1,
                        "speech_s": 5.0,
                    }
                )
        _publish(layout, doc, rid, np.stack(vectors), np.array(quality), rows)
    return str(doc["key_id"])


def _pinned(tmp_path: Path, layout: store.Layout) -> tuple[Path, Path]:
    manifest, keys_path = tmp_path / "bank.sha256", tmp_path / "keys.json"
    store.append_manifest(layout, manifest, keys_path)
    return manifest, keys_path


def test_the_check_reads_a_vendor_key_and_finds_the_shared_device(tmp_path: Path) -> None:
    layout = store.Layout(tmp_path / "bank")
    rng = np.random.default_rng(21)
    recordings = ["R1", "R2", "R3", "R4"]
    clean = _vendor_key(layout, "clean", recordings, rng, room=False)
    room = _vendor_key(layout, "room:P0+P1", recordings, rng, room=True)
    recs = [_recording(r) for r in recordings]
    agg, detail = rows_bank.row_e4(layout, {clean: "clean", room: "room:P0+P1"}, recs, 0.05)
    assert detail["n_samples"] == 24
    assert agg["e4.best.tpr"]["value"] == 1.0 and agg["e4.best.fpr"]["value"] == 0.0
    assert agg["e4.best.tpr"]["n"] == 4 and agg["e4.best.fpr"]["n"] == 20
    assert agg["e4.cannot_tell_single"]["value"] == 0.0
    assert detail["misses"] == []


def test_a_vendor_key_without_files_is_a_pending_leg(tmp_path: Path) -> None:
    layout = store.Layout(tmp_path / "bank")
    with pytest.raises(MissingKeyDataError, match="SX-L4"):
        rows_bank.row_e4(layout, {"0" * 16: "clean"}, [_recording("R1")], 0.05)


def _reference_key(
    layout: store.Layout, policy: str, producer: str, people: dict, recordings: list[str], seg: dict
) -> str:
    doc = keys.key_document(
        _identity(producer, policy, seg), stages_available=["vectors"], provenance={}
    )
    for rid in recordings:
        rows = [
            {"participant_id": who, "ref_speaker": who, "speech_s": 60.0, "sys_speaker": None}
            for who in people
        ]
        _publish(layout, doc, rid, np.stack(list(people.values())), np.ones(len(people)), rows)
    return str(doc["key_id"])


def test_matching_counts_vendor_and_baseline_answers_on_held_out_meetings(tmp_path: Path) -> None:
    layout = store.Layout(tmp_path / "bank")
    rng = np.random.default_rng(31)
    recordings = ["R1", "R2", "R3"]
    people = {f"ami:P{i}": _unit(rng)[0] for i in range(3)}
    enrol = _reference_key(
        layout,
        "speaker_reference",
        "reference",
        people,
        recordings,
        {"kind": "reference-rttm", "labels": "x"},
    )
    baseline = _reference_key(
        layout,
        "speaker_system",
        "v070-native",
        people,
        recordings,
        {"kind": "model", "name": "m", "revision": "r1"},
    )
    vendor = _vendor_key(layout, "clean", recordings, rng, room=False, people=list(people.values()))
    recs = [_recording(r) for r in recordings]
    agg, detail = rows_bank.row_e2(layout, vendor, baseline, enrol, recs, 10.0)
    assert (
        agg["e2.queries"]["value"]
        == agg["e2.baseline_correct"]["value"]
        == agg["e2.vendor_correct"]["value"]
        == 9
    )
    assert agg["e2.baseline_minus_vendor"]["value"] == 0
    assert len(detail["rows"]) == 9


def test_vendor_vectors_of_the_wrong_people_are_counted_as_misses(tmp_path: Path) -> None:
    layout = store.Layout(tmp_path / "bank")
    rng = np.random.default_rng(32)
    recordings = ["R1", "R2", "R3"]
    people = {f"ami:P{i}": _unit(rng)[0] for i in range(3)}
    enrol = _reference_key(
        layout,
        "speaker_reference",
        "reference",
        people,
        recordings,
        {"kind": "reference-rttm", "labels": "x"},
    )
    baseline = _reference_key(
        layout,
        "speaker_system",
        "v070-native",
        people,
        recordings,
        {"kind": "model", "name": "m", "revision": "r1"},
    )
    rotated = list(people.values())[1:] + list(people.values())[:1]
    vendor = _vendor_key(layout, "clean", recordings, rng, room=False, people=rotated)
    agg, _ = rows_bank.row_e2(
        layout, vendor, baseline, enrol, [_recording(r) for r in recordings], 10.0
    )
    assert agg["e2.vendor_correct"]["value"] == 0 and agg["e2.baseline_minus_vendor"]["value"] == 9


def test_shared_devices_are_left_out_of_the_voiceprint_comparison(tmp_path: Path) -> None:
    layout = store.Layout(tmp_path / "bank")
    rng = np.random.default_rng(41)
    vendor = _vendor_key(layout, "room:P0+P1", ["R1"], rng, room=True)
    from vendor_sim.bankio import load_vendor_key

    loaded = load_vendor_key(layout, vendor, [_recording("R1")])
    path = rows_bank._voice_path(layout, vendor, loaded, [_recording("R1")], 10.0)
    assert [s.participant for s in path.speakers] == ["ami:P1", "ami:P2"]


# -- the command line ---------------------------------------------------------------------------------


def _write_documents(tmp_path: Path) -> tuple[Path, Path]:
    hyp_dir, ref_dir = tmp_path / "hyp", tmp_path / "ref"
    hyp_dir.mkdir()
    ref_dir.mkdir()
    ref, hyp = _pair(wrong=False)["R"]
    (ref_dir / "R.json").write_text(
        json.dumps(
            {
                "schema": "ot-parity-ref/v1",
                "corpus": "ami",
                "recording_id": "R",
                "scored_region": list(ref.scored_region),
                "turns_rttm": "r.rttm",
                "words": [
                    {"w": w.w, "start": w.start, "end": w.end, "speaker": w.speaker}
                    for w in ref.words
                ],
            }
        )
    )
    (hyp_dir / "R.json").write_text(
        json.dumps(
            {
                "schema": "ot-parity-hyp/v1",
                "recording_id": "R",
                "system": "v070",
                "words": [],
                "turns": [
                    {"start": t.start, "end": t.end, "speaker": t.speaker} for t in hyp.turns
                ],
                "duration_s": 20.0,
            }
        )
    )
    return hyp_dir, ref_dir


def test_the_transcript_command_writes_a_gateable_score(tmp_path: Path) -> None:
    hyp_dir, ref_dir = _write_documents(tmp_path)
    out = tmp_path / "out"
    pipe = tmp_path / "pipe"
    pipe.mkdir()
    (pipe / "R.json").write_text(
        json.dumps(
            {
                "schema": "ot-parity-hyp/v1",
                "recording_id": "R",
                "system": "v070-app",
                "turns": [],
                "words": [
                    {
                        "w": w["word"],
                        "start": w["start"],
                        "end": w["end"],
                        "speaker": "P0" if i < 2 else "P1",
                    }
                    for i, w in enumerate(_words())
                ],
                "duration_s": 20.0,
            }
        )
    )
    argv = [
        "transcript",
        "--hyp",
        str(hyp_dir),
        "--ref",
        str(ref_dir),
        "--out",
        str(out),
        "--pipeline-hyp",
        str(pipe),
    ]
    assert score.main(argv) == 0
    doc = json.loads((out / "e6_word.score.json").read_text())
    assert doc["schema"] == "ot-parity-score/v1"
    assert doc["aggregate"]["wser"]["value"] == 0.0
    assert doc["aggregate"]["inventory_wser_minus_pipeline"]["value"] == 0.0


def test_the_cue_mode_needs_its_cues(tmp_path: Path) -> None:
    hyp_dir, ref_dir = _write_documents(tmp_path)
    argv = [
        "transcript",
        "--hyp",
        str(hyp_dir),
        "--ref",
        str(ref_dir),
        "--mode",
        "cue",
        "--out",
        str(tmp_path / "o"),
    ]
    assert score.main(argv) == 2


def test_the_align_command_reports_the_offset_and_the_mapping(tmp_path: Path) -> None:
    hyp_dir, ref_dir = _write_documents(tmp_path)
    timelines = tmp_path / "timelines" / "clean"
    timelines.mkdir(parents=True)
    from vendor_sim.model import dumps
    from vendor_sim.model import timeline_doc

    vendor = Timeline(
        "R",
        "ami",
        20.0,
        "clean",
        1,
        "0" * 64,
        (Participant("ami:A", ("ami:A",), ((0.0, 5.0), (10.0, 15.0))),),
    )
    (timelines / "R.timeline.json").write_text(dumps(timeline_doc(vendor)))
    out = tmp_path / "out"
    argv = [
        "align",
        "--timelines",
        str(tmp_path / "timelines"),
        "--hyp",
        str(hyp_dir),
        "--ref",
        str(ref_dir),
        "--out",
        str(out),
    ]
    assert score.main(argv) == 0
    detail = json.loads((out / "align.detail.json").read_text())["clean/R.timeline.json"]
    assert detail["offset"]["offset_s"] == 0.0 and detail["mapping"]["ami:A"]["speaker"] in {
        "S0",
        "S1",
    }


def _turn_key(
    layout: store.Layout,
    people: dict[str, np.ndarray],
    recordings: list[str],
    rng: np.random.Generator,
) -> str:
    identity = _identity("reference", "turn", {"kind": "reference-rttm", "labels": "x"})
    identity["kind"] = "turn"
    doc = keys.key_document(identity, stages_available=["vectors"], provenance={})
    for rid in recordings:
        vectors: list[np.ndarray] = []
        rows: list[dict] = []
        for who, center in people.items():
            for t in range(10):
                vectors.append(_near(rng, center, 1)[0])
                rows.append(
                    {
                        "participant_id": who,
                        "ref_speaker": who,
                        "start_s": 10.0 * t + len(rows),
                        "end_s": 10.0 * t + len(rows) + 6,
                        "speech_s": 6.0,
                        "flags": [],
                    }
                )
        _publish(layout, doc, rid, np.stack(vectors), np.ones(len(vectors)), rows, kind="turn")
    return str(doc["key_id"])


def test_the_proxy_separates_one_voice_from_two_on_reference_turn_vectors(tmp_path: Path) -> None:
    layout = store.Layout(tmp_path / "bank")
    rng = np.random.default_rng(51)
    people = {f"ami:P{i}": _unit(rng)[0] for i in range(4)}
    turn_key = _turn_key(layout, people, ["R1", "R2", "R3"], rng)
    recs = [_recording(r) for r in ("R1", "R2", "R3")]
    agg, detail = rows_bank.row_e4_proxy(layout, turn_key, recs, 0.05)
    assert detail["n_samples"] == 3 * (4 + 6)
    assert agg["e4proxy.best.tpr"]["value"] == 1.0 and agg["e4proxy.best.fpr"]["value"] == 0.0
    assert agg["e4proxy.quality.auc"]["value"] is None  # no voiceprint quality in the turn vectors


def test_the_seconds_curve_reads_a_turn_key_against_a_speaker_key(tmp_path: Path) -> None:
    layout = store.Layout(tmp_path / "bank")
    rng = np.random.default_rng(52)
    recordings = ["R1", "R2", "R3"]
    people = {f"ami:P{i}": _unit(rng)[0] for i in range(3)}
    turn_key = _turn_key(layout, people, recordings, rng)
    enrol = _reference_key(
        layout,
        "speaker_reference",
        "reference",
        people,
        recordings,
        {"kind": "reference-rttm", "labels": "y"},
    )
    agg, detail = rows_bank.row_e9(
        layout,
        turn_key,
        enrol,
        [_recording(r) for r in recordings],
        [2.0, 10.0, 40.0],
        draws=2,
        seed=1,
    )
    assert agg["e9.t40.top1"]["value"] == 1.0 and agg["e9.t40.top1"]["n"] == 18
    assert agg["e9.min_speech_s"]["value"] == 2.0
    assert detail["draws"] == 2


def test_a_statistic_with_no_samples_has_no_curve() -> None:
    samples = [
        Sample("R", "P", False, {"spread": 0.1, "min_pair": 0.9, "gap": 0.0}),
        Sample("R", "Q", True, {"spread": 0.8, "min_pair": 0.1, "gap": 0.7}),
    ]
    assert multivoice.roc(samples, "quality") is None
    assert multivoice.choose_rule(samples, "quality") is None
