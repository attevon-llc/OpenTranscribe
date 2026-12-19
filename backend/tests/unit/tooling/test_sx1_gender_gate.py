"""The sx1.* rows of parity_thresholds.json gate what the gender head evaluation writes (SX-1)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest

_REPO = Path(__file__).resolve().parents[4]
_SCRIPTS = _REPO / "scripts" / "bench"
for _path in (str(_SCRIPTS),):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import parity_gate
from gender_head import audio_model
from gender_head import evaluate
from gender_head import model
from gender_head import train
from parity.report import score_document

_THRESHOLDS = _REPO / "docs" / "results" / "benchmark-corpus" / "parity_thresholds.json"
FP = model.Fingerprint("wespeaker-test", "rev0")


def _rules() -> dict[str, dict[str, Any]]:
    rules: dict[str, dict[str, Any]] = json.loads(_THRESHOLDS.read_text())["metrics"]
    return {k: v for k, v in rules.items() if k.startswith("sx1.")}


def _result(sex, p_male, speaker):
    return evaluate.PairResult(
        "R", speaker, f"ami:{speaker}", sex, "M" if p_male >= 0.5 else "F", p_male, 30.0
    )


def _aggregate(head_p: float) -> dict[str, Any]:
    """What `head.py evaluate` writes, built from the same functions on a tiny synthetic set."""
    results = [_result("M", head_p, f"m{i}") for i in range(5)] + [
        _result("F", 1 - head_p, f"f{i}") for i in range(5)
    ]
    audio = {
        (("R", r.ref_speaker)): audio_model.AudioSpeaker(r.sex, 0.9, r.sex, [(4.0, True)])
        for r in results
    }
    agg: dict[str, Any] = {}
    for name in ("ami_test", "icsi"):
        agg |= evaluate.head_only_metrics(name, results)
        agg |= evaluate.audio_comparison(name, results, audio)
    agg |= evaluate.pooled_calibration(results, audio)
    x = np.zeros((10, model.DIM))
    x[:, 0] = [1.0 if r.sex == "M" else -1.0 for r in results]
    turns = train.Labelled(
        x,
        [r.participant for r in results],
        np.array([r.sex for r in results]),
        ["test"] * 10,
        np.full(10, 4.0),
        [{"recording_id": "R", "ref_speaker": r.ref_speaker} for r in results],
    )
    head = model.GenderHead.from_fit(
        np.where(np.arange(model.DIM) == 0, 1.0, 0.0), 0.0, 1.0, 0.0, FP
    )
    g6, _ = evaluate.bucket_comparison(head, turns, audio, FP)
    agg |= g6
    lab = train.Labelled(
        x[:2],
        ["a", "b"],
        np.array(["M", "M"]),
        ["cross"] * 2,
        np.full(2, 30.0),
        [{"recording_id": "R", "sys_speaker": "S0"}, {"recording_id": "R", "sys_speaker": "S1"}],
    )
    g5, _ = evaluate.baseline3(head, lab, {("R", "S0"): "M", ("R", "S1"): "M"}, FP)
    agg.update(g5)
    return agg


def test_every_sx1_rule_has_a_why_and_a_bound():
    rules = _rules()
    assert len(rules) >= 10
    assert all(r["family"] == "model" and "bound" in r and r["why"] for r in rules.values())


def _doc(aggregate: dict[str, Any]) -> dict[str, Any]:
    doc: dict[str, Any] = score_document("model", "sx1-gender-head", aggregate, {}, {})
    return doc


def test_the_rules_the_evaluation_can_write_pass_for_a_head_as_good_as_the_audio_model():
    doc = _doc(_aggregate(0.97))
    written = doc["aggregate"]
    gated = {k: r for k, r in _rules().items() if r["metric"] in written}
    assert len(gated) >= 7, sorted(gated)
    # Rows still waiting for a leg (G-2 on rust-speakrs, G-8) have no metric yet.
    assert all(("g2" in k or "g8" in k) for k in set(_rules()) - set(gated))
    for key, rule in gated.items():
        assert parity_gate._evaluate(key, rule, doc).ok, key


def test_the_gate_treats_a_row_with_no_metric_as_an_input_error_not_a_pass(tmp_path):
    path = tmp_path / "scores.json"
    path.write_text(json.dumps(_doc(_aggregate(0.97))))
    with pytest.raises(parity_gate.InputError):
        parity_gate.run(path, _THRESHOLDS, "model", "sx1.")


def test_a_head_with_more_errors_than_the_audio_model_fails_g1():
    aggregate = _aggregate(0.97)
    aggregate["ami_test.errors_minus_audio"] = {"value": 1, "n": 10}
    rule = _rules()["sx1.g1.ami_test.errors_minus_audio"]
    assert not parity_gate._evaluate("sx1.g1.ami_test.errors_minus_audio", rule, _doc(aggregate)).ok


def test_the_ece_bar_separates_a_calibrated_head_from_an_overconfident_one():
    rule = _rules()["sx1.g4.ece_pooled"]
    written = _aggregate(0.97)
    assert written["pooled.head_ece"]["value"] == pytest.approx(0.03)
    assert parity_gate._evaluate("sx1.g4.ece_pooled", rule, _doc(written)).ok
    written["pooled.head_ece"] = {"value": 0.06, "n": 10}
    assert not parity_gate._evaluate("sx1.g4.ece_pooled", rule, _doc(written)).ok
