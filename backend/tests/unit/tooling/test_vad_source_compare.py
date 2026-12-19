"""An arm's decode run against the A0 run (scripts/bench/vad_source/compare.py) and the sx2.* gate rows.

CPU only: the runs are tiny ``run-baseline3.sh`` directories built here from the real scorer, and
the gate is ``parity_gate.py`` over the committed ``parity_thresholds.json``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_SCRIPTS = _REPO / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import parity_gate
from parity import asr_metrics
from parity import report
from parity import schema
from vad_source import compare
from vad_source import metrics
from vendor_sim.transcript import OurTurn

SR = 16000

_THRESHOLDS = _REPO / "docs" / "results" / "benchmark-corpus" / "parity_thresholds.json"
# 180 reference words, 0.5 s apart, with no speech from 21 s to 31 s.
_REF_WORDS = [(f"w{i}", 1.0 + 0.5 * i, 1.0 + 0.5 * i + 0.3) for i in range(200) if not 40 <= i < 60]
_DURATION = 120.0
# One speaker over the whole file, named like the reference's, shared by both runs.
_TURNS = {"R1": (OurTurn(0.0, _DURATION, "A"),)}


def _ref(refs: Path) -> schema.Reference:
    doc = {
        "schema": schema.REF_SCHEMA,
        "corpus": "ami",
        "recording_id": "R1",
        "turns_rttm": "x.rttm",
        "scored_region": [0.0, _DURATION],
        "words": [{"w": w, "start": a, "end": b, "speaker": "A"} for w, a, b in _REF_WORDS],
    }
    (refs / "ami").mkdir(parents=True, exist_ok=True)
    (refs / "ami" / "R1.json").write_text(json.dumps(doc))
    return schema.parse_reference(doc)


def _run(
    root: Path,
    refs: Path,
    name: str,
    hyp_words: list[tuple[str, float, float]],
    windows: list[tuple[float, float]],
) -> Path:
    run = root / name
    hyp_doc = {
        "schema": schema.HYP_SCHEMA,
        "recording_id": "R1",
        "system": name,
        "duration_s": _DURATION,
        "turns": [],
        "words": [{"w": w, "start": a, "end": b, "speaker": None} for w, a, b in hyp_words],
    }
    (run / "native" / name).mkdir(parents=True)
    (run / "native" / name / "R1.json").write_text(json.dumps(hyp_doc))
    counts = asr_metrics.count_recording(_ref(refs), schema.parse_hypothesis(hyp_doc))
    doc = report.score_document(
        "asr",
        name,
        asr_metrics.summarize([counts]),
        {"R1": asr_metrics.summarize([counts])},
        {"R1": (0.0, _DURATION)},
    )
    (run / "scores.native.json").write_text(report.dumps(doc))
    ranges = [[[int(a * SR), int(b * SR)]] for a, b in windows]
    wdoc = {"windows": [{"offset": 0.0, "duration": 1.0, "ranges": r} for r in ranges]}
    (run / "fw" / "windows" / "R1").mkdir(parents=True)
    (run / "fw" / "windows" / "R1" / "windows.json").write_text(json.dumps(wdoc))
    return run


def _gate(tmp_path: Path, arm: Path, base: Path, refs: Path) -> dict[str, bool]:
    doc = compare.compare(
        compare.read_run(arm, "native", refs, _TURNS),
        compare.read_run(base, "native", refs, _TURNS),
        "arm",
        "a0",
    )
    out = tmp_path / "compare.json"
    out.write_text(report.dumps(doc))
    code, table = parity_gate.run(out, _THRESHOLDS, "whisper", "sx2.")
    cells = [line.split("|") for line in table.splitlines() if line.startswith("| ")]
    rows = [c for c in cells if c[-2].strip() in ("pass", "FAIL")]
    assert code == (0 if all(c[-2].strip() == "pass" for c in rows) else 1)
    return {c[1].strip(): c[-2].strip() == "pass" for c in rows}


def test_an_arm_equal_to_a0_passes_every_sx2_row(tmp_path: Path) -> None:
    refs = tmp_path / "refs"
    hyp = list(_REF_WORDS)
    windows = [(0.0, 110.0)]
    a0 = _run(tmp_path, refs, "a0", hyp, windows)
    arm = _run(tmp_path, refs, "arm", hyp, windows)
    result = _gate(tmp_path, arm, a0, refs)
    assert len(result) == 9 and all(result.values()), result


def test_missed_speech_and_hallucination_fail_their_own_rows(tmp_path: Path) -> None:
    refs = tmp_path / "refs"
    a0 = _run(tmp_path, refs, "a0", list(_REF_WORDS), [(0.0, 110.0)])
    # The arm's windows stop at 90 s, so the 22 reference words after it are missed, and it also
    # transcribes a word in the 10 s gap where nobody speaks.
    hyp = [w for w in _REF_WORDS if w[1] < 90.0] + [("ghost", 26.0, 26.3)]
    arm = _run(tmp_path, refs, "arm", hyp, [(0.0, 90.0)])
    result = _gate(tmp_path, arm, a0, refs)
    assert result["v4.missed_speech_pooled_minus_a0"] is False
    assert result["v3.hallucination_rate_worst_file_minus_a0"] is False
    assert result["v2.insertion_rate_worst_file_minus_a0"] is False
    assert result["v1.wer_worst_file_minus_a0"] is False


def test_an_arm_that_removes_a_hallucination_passes_where_a0_had_one(tmp_path: Path) -> None:
    refs = tmp_path / "refs"
    noisy = [*_REF_WORDS, ("ghost", 26.0, 26.3)]
    a0 = _run(tmp_path, refs, "a0", noisy, [(0.0, 110.0)])
    arm = _run(tmp_path, refs, "arm", list(_REF_WORDS), [(0.0, 110.0)])
    result = _gate(tmp_path, arm, a0, refs)
    assert all(result.values()), result
    doc = json.loads((tmp_path / "compare.json").read_text())
    assert doc["aggregate"]["hallucination_rate_worst_file_minus_a0"]["value"] < 0


def test_runs_of_different_recordings_are_refused(tmp_path: Path) -> None:
    refs = tmp_path / "refs"
    a0 = _run(tmp_path, refs, "a0", list(_REF_WORDS), [(0.0, 110.0)])
    arm = compare.read_run(a0, "native", refs)
    other = compare.Run(arm.pooled, {})
    with pytest.raises(SystemExit, match="recordings differ"):
        compare.compare(arm, other, "x", "y")


def test_far_words_are_hypothesis_words_over_a_second_from_any_reference_word() -> None:
    reference = [(10.0, 11.0), (20.0, 21.0)]
    mids = [5.0, 9.5, 10.5, 12.0, 12.01, 15.0, 19.0, 22.0, 22.5]
    assert metrics.words_far_from(mids, reference) == 4  # 5.0, 12.01, 15.0, 22.5
    assert metrics.words_far_from([1.0], []) == 1


def test_unlabelled_words_without_turns_give_no_speaker_rows_and_the_gate_refuses(
    tmp_path: Path,
) -> None:
    refs = tmp_path / "refs"
    a0 = _run(tmp_path, refs, "a0", list(_REF_WORDS), [(0.0, 110.0)])
    arm = _run(tmp_path, refs, "arm", list(_REF_WORDS), [(0.0, 110.0)])
    doc = compare.compare(
        compare.read_run(arm, "native", refs), compare.read_run(a0, "native", refs), "arm", "a0"
    )
    assert "cpwer_pooled_minus_a0" not in doc["aggregate"]
    assert "wser_pooled_minus_a0" not in doc["aggregate"]
    assert set(doc["not_measured"]) == {"cpwer_pooled_minus_a0", "wser_pooled_minus_a0"}
    out = tmp_path / "compare.json"
    out.write_text(report.dumps(doc))
    with pytest.raises(parity_gate.InputError, match="cpwer_pooled_minus_a0"):
        parity_gate.run(out, _THRESHOLDS, "whisper", "sx2.")


def test_speaker_rows_are_scored_on_words_assigned_to_the_shared_turns(tmp_path: Path) -> None:
    refs = tmp_path / "refs"
    a0 = _run(tmp_path, refs, "a0", list(_REF_WORDS), [(0.0, 110.0)])
    arm = _run(tmp_path, refs, "arm", list(_REF_WORDS), [(0.0, 110.0)])
    # The shared turns call the speaker "B", the reference's is "A": cpWER stays a pure
    # relabelling (0), and a turn that covers only half the file would leave words to the
    # nearest turn, not to nobody.
    right = compare.read_run(arm, "native", refs, _TURNS)
    assert right.pooled["cpwer"] == 0.0 and right.pooled["wser"] == 0.0
    split = {"R1": (OurTurn(0.0, 60.0, "A"), OurTurn(60.0, _DURATION, "B"))}
    wrong = compare.read_run(arm, "native", refs, split)
    assert wrong.pooled["cpwer"] > 0.0
    assert wrong.pooled["wser"] > 0.0
