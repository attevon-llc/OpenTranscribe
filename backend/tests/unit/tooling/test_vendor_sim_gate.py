"""The sx4.* gate rows (SX-4): each rule reads a metric the scorer writes, and bites in its direction."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import parity_gate
from parity.report import dumps
from parity.report import metric
from parity.report import score_document
from parity.schema import Hypothesis
from parity.schema import HypWord
from parity.schema import Reference
from parity.schema import RefWord
from parity.schema import Turn
from vendor_sim import rows_text

_THRESHOLDS = (
    _SCRIPTS.parents[1] / "docs" / "results" / "benchmark-corpus" / "parity_thresholds.json"
)


def _gate(tmp_path: Path, family: str, prefix: str, **metrics: float) -> int:
    doc = score_document(
        "voiceprint", "t", {k.replace("__", "."): metric(v, 9) for k, v in metrics.items()}, {}, {}
    )
    scores = tmp_path / "scores.json"
    scores.write_text(json.dumps(doc))
    code, _ = parity_gate.run(scores, _THRESHOLDS, family, prefix)
    return int(code)


@pytest.mark.parametrize(
    ("prefix", "good", "bad"),
    [
        (
            "sx4.e1.",
            {"e1__pair_min_cosine": 0.97, "e1__pair_p1_cosine": 0.97},
            {"e1__pair_min_cosine": 0.9, "e1__pair_p1_cosine": 0.97},
        ),
        ("sx4.e2.", {"e2__baseline_minus_vendor": 0}, {"e2__baseline_minus_vendor": 1}),
        ("sx4.e3.", {"e3__errors": 0}, {"e3__errors": 1}),
        (
            "sx4.e4.",
            {"e4__best__tpr": 0.97, "e4__best__fpr": 0.02},
            {"e4__best__tpr": 0.97, "e4__best__fpr": 0.08},
        ),
        (
            "sx4.e4.",
            {"e4__best__tpr": 1.0, "e4__best__fpr": 0.0},
            {"e4__best__tpr": 0.8, "e4__best__fpr": 0.0},
        ),
        ("sx4.e9.", {"e9__min_speech_s": 10.0}, {"e9__min_speech_s": 20.0}),
    ],
)
def test_voiceprint_rows_pass_inside_the_bar_and_fail_outside(
    tmp_path: Path, prefix: str, good: dict, bad: dict
) -> None:
    assert _gate(tmp_path, "voiceprint", prefix, **good) == 0
    assert _gate(tmp_path, "voiceprint", prefix, **bad) == 1


def test_the_fallback_and_transcript_rows_are_diarization_rows(tmp_path: Path) -> None:
    assert _gate(tmp_path, "diar", "sx4.e5.", e5__der_delta=-0.09) == 0
    assert _gate(tmp_path, "diar", "sx4.e5.", e5__der_delta=0.03) == 1
    assert _gate(tmp_path, "diar", "sx4.e6.word.", inventory_wser_minus_pipeline=-0.0015) == 0
    assert _gate(tmp_path, "diar", "sx4.e6.word.", inventory_wser_minus_pipeline=0.006) == 1
    assert _gate(tmp_path, "diar", "sx4.e6.cue.", inventory_wser_minus_pipeline=0.015) == 0
    assert _gate(tmp_path, "diar", "sx4.e6.cue.", inventory_wser_minus_pipeline=0.03) == 1


def test_a_missing_metric_is_an_input_error_never_a_pass(tmp_path: Path) -> None:
    with pytest.raises(parity_gate.InputError, match="e4.best.fpr"):
        _gate(tmp_path, "voiceprint", "sx4.e4.", e4__best__tpr=1.0)


def test_the_scorer_writes_the_metric_the_transcript_rules_read(tmp_path: Path) -> None:
    words = (
        RefWord("alpha", 0.5, 1.0, "A"),
        RefWord("beta", 1.2, 1.8, "A"),
        RefWord("gamma", 10.5, 11.0, "B"),
    )
    ref = Reference("R", "ami", words, "r.rttm", (0.0, 20.0))
    ours = Hypothesis("R", "v070", (), (Turn(0.0, 5.0, "S0"), Turn(10.0, 15.0, "S1")), 20.0)
    pipe = Hypothesis(
        "R", "app", tuple(HypWord(w.w, w.start or 0.0, w.end or 0.0, "P") for w in words), (), 20.0
    )
    agg, per, regions = rows_text.row_e6({"R": (ref, ours)}, "word", None, {"R": pipe})
    scores = tmp_path / "scores.json"
    scores.write_text(dumps(score_document("asr", "sx4-e6-word", agg, per, regions)))
    code, table = parity_gate.run(scores, _THRESHOLDS, "diar", "sx4.e6.word.")
    assert code == 0 and "wser_delta" in table
