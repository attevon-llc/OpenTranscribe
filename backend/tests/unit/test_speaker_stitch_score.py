"""speaker_stitch scorer: DER against hand-computed values, merge/split, stability, live logs."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from speaker_stitch.der import compute_der
from speaker_stitch.hypothesis import load_hypothesis
from speaker_stitch.hypothesis import load_live
from speaker_stitch.hypothesis import load_transcript
from speaker_stitch.score_speakers import main
from speaker_stitch.score_speakers import score

REF = [(0.0, 10.0, "A"), (10.0, 20.0, "B"), (20.0, 30.0, "C"), (30.0, 40.0, "A")]


def _rename(turns, mapping):
    return [(s, e, mapping.get(spk, spk)) for s, e, spk in turns]


def test_perfect_hypothesis_with_other_names_scores_zero() -> None:
    hyp = _rename(REF, {"A": "z", "B": "y", "C": "x"})
    r = score(REF, hyp)
    assert r["der"]["der"] == 0.0
    assert r["speaker_count"]["error"] == 0
    assert r["merged_hyp_speakers"] == [] and r["split_ref_speakers"] == []
    assert r["label_stability"]["relabels_total"] == 0


def test_der_components_match_hand_computation() -> None:
    ref = [(0.0, 10.0, "A"), (10.0, 20.0, "B")]
    confusion = compute_der(ref, [(0.0, 12.0, "X"), (12.0, 20.0, "Y")])
    assert (confusion.confusion_s, confusion.missed_s, confusion.false_alarm_s) == (2.0, 0.0, 0.0)
    assert confusion.der == pytest.approx(0.1)
    missed = compute_der(ref, [(0.0, 10.0, "X"), (10.0, 18.0, "Y")])
    assert (missed.missed_s, missed.confusion_s) == (2.0, 0.0)
    fa = compute_der(ref, [(0.0, 10.0, "X"), (10.0, 25.0, "Y")])
    assert fa.false_alarm_s == 5.0 and fa.der == pytest.approx(0.25)


def test_overlapped_speech_is_scored() -> None:
    ref = [(0.0, 10.0, "A"), (5.0, 15.0, "B")]
    assert compute_der(ref, ref).der == 0.0
    one_speaker = compute_der(ref, [(0.0, 15.0, "X")])
    assert one_speaker.missed_s == 5.0  # the 5 s of two-speaker overlap miss one speaker
    assert one_speaker.confusion_s == 5.0  # X maps to A (10 s); B's solo 5 s are wrong
    assert one_speaker.der == pytest.approx(10.0 / 20.0)


def test_collar_forgives_boundary_jitter() -> None:
    ref = [(0.0, 10.0, "A"), (10.0, 20.0, "B")]
    hyp = [(0.0, 10.2, "X"), (10.2, 20.0, "Y")]
    assert compute_der(ref, hyp, collar=0.0).der == pytest.approx(0.2 / 20.0)
    assert compute_der(ref, hyp, collar=0.25).der == 0.0


def test_merged_hypothesis_is_flagged() -> None:
    hyp = _rename(REF, {"B": "A"})
    r = score(REF, hyp)
    assert r["merged_hyp_speakers"] == [{"hyp": "A", "refs": ["A", "B"]}]
    assert r["speaker_count"]["error"] == -1
    assert r["der"]["der"] == pytest.approx(10.0 / 40.0)
    assert r["split_ref_speakers"] == []


def test_split_speaker_is_flagged() -> None:
    hyp = [(0.0, 10.0, "x"), (10.0, 20.0, "y"), (20.0, 30.0, "z"), (30.0, 40.0, "w")]
    r = score(REF, hyp)
    assert r["split_ref_speakers"] == [{"ref": "A", "hyps": ["w", "x"]}]
    assert r["speaker_count"]["error"] == 1


def test_relabel_over_time_is_counted() -> None:
    ref = [(i * 10.0, i * 10.0 + 10.0, "A") for i in range(4)]
    hyp = [(0.0, 20.0, "1"), (20.0, 40.0, "2")]
    r = score(ref, hyp)
    assert r["label_stability"]["relabels_total"] == 1
    assert r["label_stability"]["speakers_with_relabels"] == ["A"]


def test_hyp_with_tiny_extra_speaker_counts_raw_and_significant() -> None:
    hyp = [*REF, (3.0, 3.5, "glitch")]
    c = score(REF, hyp)["speaker_count"]
    assert (c["ref"], c["hyp"], c["hyp_significant"]) == (3, 4, 3)


def _write_events(path: Path, events: list[dict]) -> None:
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n")


def test_live_log_resolves_relabels_and_provisional_turns(tmp_path: Path) -> None:
    ev = [
        {"type": "speaker", "seq": 1, "t": 3.0, "speaker": 1, "first_heard": 0.5},
        {
            "type": "turn",
            "seq": 2,
            "t": 3.0,
            "start": 0.0,
            "end": 10.0,
            "speaker": 1,
            "provisional": True,
        },
        {
            "type": "turn",
            "seq": 3,
            "t": 11.0,
            "start": 0.0,
            "end": 10.0,
            "speaker": 1,
            "provisional": False,
        },
        {"type": "speaker", "seq": 4, "t": 14.0, "speaker": 2, "first_heard": 10.5},
        {
            "type": "turn",
            "seq": 5,
            "t": 14.0,
            "start": 10.0,
            "end": 20.0,
            "speaker": 2,
            "provisional": True,
        },
        {"type": "speaker", "seq": 6, "t": 25.0, "speaker": 3, "first_heard": 20.2},
        {
            "type": "turn",
            "seq": 7,
            "t": 30.0,
            "start": 20.0,
            "end": 30.0,
            "speaker": 3,
            "provisional": False,
        },
        {"type": "speaker_relabel", "seq": 8, "t": 31.0, "from": 3, "to": 1, "reason": "merge"},
    ]
    path = tmp_path / "live.jsonl"
    _write_events(path, [{"recv_us": i, "event": e} for i, e in enumerate(ev)])
    log = load_live(path)
    assert sorted(log.turns) == [(0.0, 10.0, "1"), (10.0, 20.0, "2"), (20.0, 30.0, "1")]
    turns, live = load_hypothesis(path)
    assert live is not None and turns == log.turns

    r = score([(0.0, 10.0, "A"), (10.0, 20.0, "B"), (20.0, 30.0, "C")], turns, live)
    ttl = r["time_to_first_label"]["per_speaker"]
    assert ttl["A"]["label_latency_s"] == pytest.approx(3.0)
    assert ttl["B"]["label_latency_s"] == pytest.approx(4.0)
    assert ttl["B"]["first_heard_lag_s"] == pytest.approx(0.5)
    assert r["time_to_first_label"]["relabel_events"] == 1
    assert r["merged_hyp_speakers"] == [{"hyp": "1", "refs": ["A", "C"]}]


def test_speaker_that_never_got_a_label_is_reported(tmp_path: Path) -> None:
    path = tmp_path / "live.json"
    path.write_text(
        json.dumps(
            [
                {"type": "turn", "seq": 1, "t": 5.0, "start": 0.0, "end": 10.0, "speaker": 1},
                {"type": "speaker", "seq": 2, "t": 1.0, "speaker": 1, "first_heard": 0.0},
            ]
        )
    )
    turns, live = load_hypothesis(path)
    r = score([(0.0, 10.0, "A"), (10.0, 20.0, "B")], turns, live)
    assert r["time_to_first_label"]["unlabelled"] == 1
    assert r["time_to_first_label"]["per_speaker"]["B"]["label_latency_s"] is None


@pytest.mark.parametrize(
    "doc",
    [
        [
            {"start": 0, "end": 5, "speaker": "SPEAKER_00"},
            {"start": 5, "end": 9, "speaker": {"label": "B"}},
        ],
        {
            "segments": [
                {"start": 0, "end": 5, "speaker_label": "SPEAKER_00"},
                {"start_time": 5, "end_time": 9, "speaker_id": 7},
            ]
        },
        {
            "transcript": {
                "segments": [
                    {"start": 0, "end": 5, "speaker": 0},
                    {"start": 5, "end": 9, "speaker": 1},
                ]
            }
        },
    ],
)
def test_transcript_json_shapes(tmp_path: Path, doc) -> None:
    path = tmp_path / "t.json"
    path.write_text(json.dumps(doc))
    turns = load_transcript(path)
    assert len(turns) == 2 and len({t[2] for t in turns}) == 2
    assert load_hypothesis(path)[1] is None


def test_cli_writes_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ref, hyp, out = tmp_path / "r.rttm", tmp_path / "h.rttm", tmp_path / "o.json"
    for path, turns in ((ref, REF), (hyp, _rename(REF, {"B": "A"}))):
        path.write_text(
            "".join(
                f"SPEAKER f 1 {s:.3f} {e - s:.3f} <NA> <NA> {k} <NA> <NA>\n" for s, e, k in turns
            )
        )
    assert main(["--ref", str(ref), "--hyp", str(hyp), "--json", str(out)]) == 0
    report = json.loads(out.read_text())
    assert report["schema"] == "ot-speaker-score/v1" and report["merged_hyp_speakers"]
    assert "merged 1" in capsys.readouterr().out
