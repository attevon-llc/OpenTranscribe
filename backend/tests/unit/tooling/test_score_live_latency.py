"""``score_live_latency.py`` scores an ``ot-live-run/v1`` log; ``parity_gate.py --live-report``
gates the result against the ``live.*`` rules.

The logs are built here, frame by frame, so every expected number is known: a frame ``n`` leaves
at ``n * 40 ms``, and an event is received a fixed delay after the frame holding the end of its
last word. CPU only, no stack.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts"
_GATE = _SCRIPTS / "bench" / "parity_gate.py"
_THRESHOLDS = _SCRIPTS.parent / "docs" / "results" / "benchmark-corpus" / "parity_thresholds.json"
FRAME_US = 40_000
FRAME_SAMPLES = 640


def _scorer():
    spec = importlib.util.spec_from_file_location(
        "score_live_latency", _SCRIPTS / "bench" / "score_live_latency.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # @dataclass looks its module up here
    spec.loader.exec_module(module)
    return module


scorer = _scorer()


def _frames(session: int, seconds: int) -> list[dict[str, Any]]:
    return [
        {"k": "f", "s": session, "n": n, "fs": n * FRAME_SAMPLES, "us": n * FRAME_US}
        for n in range(seconds * 25)
    ]


def _event(session: int, us: int, ev: dict[str, Any]) -> dict[str, Any]:
    return {"k": "e", "s": session, "us": us, "ev": ev}


def _arrival(end_s: float, delay_ms: float) -> int:
    """When an event about the word that ends at ``end_s`` is received, ``delay_ms`` after the frame
    that holds the word's last sample left."""
    frame = int((round(end_s * 16_000) - 1) // FRAME_SAMPLES)
    return frame * FRAME_US + round(delay_ms * 1000)


def _partials(delay_ms: float, seconds: int = 10) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = [
        _event(0, 0, {"type": "ready", "engine": "nvidia_streaming", "seq": 1})
    ]
    # A partial holds the whole uncommitted tail, so partial s shows w1..ws and only ws is new.
    for s in range(1, seconds + 1):
        words = [
            {"w": f"w{i}", "start": i - 0.5, "end": float(i), "conf": 0.9} for i in range(1, s + 1)
        ]
        ev = {
            "type": "partial",
            "utt": 1,
            "rev": s,
            "text": " ".join(f"w{i}" for i in range(1, s + 1)),
            "words": words,
            "seq": s + 1,
        }
        rows.append(_event(0, _arrival(float(s), delay_ms), ev))
    return rows


def _write_run(path: Path, rows: list[dict[str, Any]], plan: dict[str, Any] | None = None) -> Path:
    header = {"k": "run", "schema": "ot-live-run/v1", "started_unix_us": 0, "plan": plan or {}}
    path.write_text("\n".join(json.dumps(r) for r in [header, *rows]) + "\n")
    return path


def _score(tmp_path: Path, rows: list[dict[str, Any]], **kw: Any) -> dict[str, Any]:
    result: dict[str, Any] = scorer.score(
        scorer.load_run(_write_run(tmp_path / "run.jsonl", rows)), **kw
    )
    return result


def _value(doc: dict[str, Any], key: str) -> float:
    return float(doc["aggregate"][key]["value"])


def test_first_word_latency_is_the_event_minus_the_send_of_the_frame_holding_the_word(tmp_path):
    doc = _score(tmp_path, [*_frames(0, 12), *_partials(250)])
    assert _value(doc, "live.streaming.first_word_ms.p50") == pytest.approx(250)
    assert _value(doc, "live.streaming.first_word_ms.p95") == pytest.approx(250)
    assert doc["aggregate"]["live.streaming.first_word_ms.p50"]["n"] == 10


def test_a_word_is_counted_once_at_the_first_event_that_holds_it(tmp_path):
    rows = [*_frames(0, 3), *_partials(100, seconds=1)]
    # The same word again, later (a revised partial): not a second sample.
    again = {
        "type": "partial",
        "utt": 1,
        "rev": 2,
        "words": [{"w": "w1", "start": 0.5, "end": 1.0}],
    }
    rows.append(_event(0, _arrival(1.0, 900), again))
    assert _score(tmp_path, rows)["aggregate"]["live.streaming.first_word_ms.p50"]["n"] == 1


def test_a_redecode_engine_is_keyed_by_engine_and_session_bucket(tmp_path):
    rows = [*_frames(0, 3), *_partials(400, seconds=2)]
    rows[len(_frames(0, 3))] = _event(0, 0, {"type": "ready", "engine": "parakeet", "seq": 1})
    doc = _score(tmp_path, rows)
    assert "live.redecode.parakeet.s1.first_word_ms.p50" in doc["aggregate"]
    assert "live.streaming.first_word_ms.p50" not in doc["aggregate"]


def test_eou_is_measured_from_the_endpoint_to_the_last_final_of_the_utterance(tmp_path):
    final = {
        "type": "final",
        "utt": 1,
        "idx": 0,
        "eou": True,
        "seq": 2,
        "words": [{"w": "a", "start": 0.1, "end": 2.0, "conf": 1.0}],
    }
    rows = [*_frames(0, 4), _event(0, _arrival(2.0, 700), final)]
    assert _value(_score(tmp_path, rows), "live.streaming.eou_final_ms.p50") == pytest.approx(700)


def _final(utt: int, idx: int, words: list[str], seq: int) -> dict[str, Any]:
    return {
        "type": "final",
        "utt": utt,
        "idx": idx,
        "seq": seq,
        "words": [{"w": w, "start": 0.0, "end": 0.1} for w in words],
    }


def test_an_appended_final_is_stable_and_a_rewritten_one_is_counted(tmp_path):
    ok = [_event(0, 1, _final(1, 0, ["a", "b"], 1)), _event(0, 2, _final(1, 2, ["c"], 2))]
    assert _value(_score(tmp_path, [*_frames(0, 1), *ok]), "live.committed_word_changes") == 0
    rewritten = [*ok, _event(0, 3, _final(1, 1, ["B"], 3))]
    assert (
        _value(_score(tmp_path, [*_frames(0, 1), *rewritten]), "live.committed_word_changes") == 1
    )
    resent_same = [*ok, _event(0, 3, _final(1, 1, ["b"], 3))]
    assert (
        _value(_score(tmp_path, [*_frames(0, 1), *resent_same]), "live.committed_word_changes") == 0
    )
    gap = [_event(0, 1, _final(1, 5, ["x"], 1))]
    assert _value(_score(tmp_path, [*_frames(0, 1), *gap]), "live.committed_word_changes") == 1


def test_a_seq_that_does_not_increase_counts_as_a_change(tmp_path):
    rows = [_event(0, 1, {"type": "ready", "seq": 2}), _event(0, 2, {"type": "degraded", "seq": 2})]
    assert _value(_score(tmp_path, [*_frames(0, 1), *rows]), "live.committed_word_changes") == 1


def test_the_first_frame_of_a_session_is_seq_0(tmp_path):
    # The engine's sink numbers a session's frames from 0 (`ready` is seq 0), so a log that
    # starts at 0 and only increases has changed nothing.
    rows = [
        _event(0, 1, {"type": "ready", "engine": "parakeet", "seq": 0}),
        _event(0, 2, _final(1, 0, ["a"], 1)),
        _event(1, 3, {"type": "ready", "engine": "parakeet", "seq": 0}),
    ]
    assert _value(_score(tmp_path, [*_frames(0, 1), *rows]), "live.committed_word_changes") == 0


def test_a_profile_still_named_1500_ms_after_its_delete_is_reported_as_1500_ms(tmp_path):
    uuid = "11111111-2222-3333-4444-555555555555"
    mark = {"k": "mark", "name": "delete", "profile": uuid, "us": 10_000_000}
    named = {
        "type": "speaker_suggestion",
        "speaker": 1,
        "profile_uuid": uuid,
        "band": "high",
        "seq": 1,
    }
    rows = [*_frames(0, 1), mark, _event(0, 11_500_000, named)]
    assert _value(_score(tmp_path, rows), "live.vp.erasure_ms") == pytest.approx(1500)


def test_high_band_precision_counts_matches_against_the_enrolment_truth(tmp_path):
    def ident(speaker: int, uuid: str, seq: int) -> dict[str, Any]:
        return {"type": "speaker_identity", "speaker": speaker, "profile_uuid": uuid, "seq": seq}

    rows = [*_frames(0, 1), _event(0, 1, ident(1, "p1", 1)), _event(0, 2, ident(2, "WRONG", 2))]
    doc = _score(tmp_path, rows, truth={"0": {"1": "p1", "2": "p2"}})
    assert _value(doc, "live.vp.high_precision") == pytest.approx(0.5)


def test_engine_histograms_give_quantiles_from_the_end_minus_the_start_scrape():
    def scrape(counts: list[int]) -> str:
        bounds = ["0.01", "0.02", "0.05", "+Inf"]
        total = 0
        lines = []
        for le, c in zip(bounds, counts, strict=True):
            total += c
            lines.append(f'ot_engine_live_ingress_seconds_bucket{{le="{le}"}} {total}')
        return "\n".join(lines)

    run = scorer.Run(
        plan={}, metrics={"start": scrape([0, 0, 0, 0]), "end": scrape([50, 45, 5, 0])}
    )
    p50, p95, n = scorer.engine_rows(run)["live.transport.ingress_ms"]
    assert n == 100
    assert p50 == pytest.approx(10.0)  # rank 50 is the last of the first bucket: 10 ms
    assert p95 == pytest.approx(20.0)  # rank 95 is the last of the second bucket


def test_a_log_without_a_header_or_with_a_wrong_schema_is_an_input_error(tmp_path):
    path = tmp_path / "bad.jsonl"
    path.write_text(json.dumps({"k": "f", "s": 0, "n": 0, "fs": 0, "us": 0}) + "\n")
    with pytest.raises(scorer.InputError, match="no `run` header"):
        scorer.load_run(path)
    path.write_text(json.dumps({"k": "run", "schema": "other/v9"}) + "\n")
    with pytest.raises(scorer.InputError, match="schema"):
        scorer.load_run(path)


def test_hypotheses_are_shifted_into_recording_time_by_the_plan_offset(tmp_path):
    plan = {"sessions": [{"index": 0, "recording_id": "EN2002a", "audio_offset_s": 300.0}]}
    final = {
        "type": "final",
        "utt": 1,
        "idx": 0,
        "speaker": 2,
        "seq": 1,
        "words": [{"w": "hi", "start": 1.0, "end": 1.5, "conf": 0.8}],
    }
    turn = {"type": "turn", "start": 1.0, "end": 2.0, "speaker": 2, "provisional": False, "seq": 2}
    run = scorer.load_run(
        _write_run(tmp_path / "r.jsonl", [_event(0, 1, final), _event(0, 2, turn)], plan)
    )
    doc = scorer.hypotheses(run)["EN2002a.s0"]
    assert doc["schema"] == "ot-parity-hyp/v1"
    assert doc["words"][0]["start"] == 301.0 and doc["words"][0]["speaker"] == "S2"
    assert doc["turns"] == [{"start": 301.0, "end": 302.0, "speaker": "S2"}]


# ---- the gate over a live report: the planted regression, watched red then green -------------


def _gate(tmp_path: Path, bound: float, delay_ms: float) -> subprocess.CompletedProcess[str]:
    run = _write_run(tmp_path / "run.jsonl", [*_frames(0, 12), *_partials(delay_ms)])
    report = tmp_path / "live.json"
    report.write_text(json.dumps(scorer.score(scorer.load_run(run))))
    rules = {
        "schema": "ot-parity-thresholds/v1",
        "metrics": {
            "live.streaming.first_word_ms.p50": {
                "family": "live",
                "direction": "lower_is_better",
                "bound": bound,
            }
        },
    }
    thresholds = tmp_path / "thr.json"
    thresholds.write_text(json.dumps(rules))
    return subprocess.run(
        [sys.executable, str(_GATE), "--live-report", str(report), "--thresholds", str(thresholds)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_250_ms_first_word_fails_a_200_ms_bound_and_passes_a_300_ms_bound(tmp_path):
    red = _gate(tmp_path, bound=200, delay_ms=250)
    assert red.returncode == 1, red.stdout + red.stderr
    assert "FAIL" in red.stdout
    green = _gate(tmp_path, bound=300, delay_ms=250)
    assert green.returncode == 0, green.stdout + green.stderr


def test_a_live_report_with_a_wrong_schema_is_an_input_error(tmp_path):
    report = tmp_path / "live.json"
    report.write_text(json.dumps({"schema": "ot-parity-score/v1", "aggregate": {}}))
    thresholds = tmp_path / "thr.json"
    thresholds.write_text(json.dumps({"schema": "ot-parity-thresholds/v1", "metrics": {}}))
    result = subprocess.run(
        [sys.executable, str(_GATE), "--live-report", str(report), "--thresholds", str(thresholds)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2


# Rows other tools measure: online DER and word timing come from ``score_diar_parity.py`` and
# ``score_asr_parity.py`` over the ``--hyp-dir`` files and are gated from those score files with
# ``--key-prefix live.``.
_EXTERNAL = {"live.diar.online_der", "live.final.word_start_median_abs_s"}


def test_every_committed_live_rule_is_produced_by_the_scorer_or_named_as_external():
    rules = json.loads(_THRESHOLDS.read_text())["metrics"]
    live = {k for k, v in rules.items() if v["family"] == "live"}
    assert live, "control: the thresholds file has live rules"
    produced = (
        {f"{k}.{q}" for k in scorer.ENGINE_HISTOGRAMS.values() for q in ("p50", "p95")}
        | {
            f"live.{name}.{q}"
            for name in (
                "streaming.first_word_ms",
                "streaming.eou_final_ms",
                "diar.label_ms",
                "vp.identity_ms",
            )
            for q in ("p50", "p95")
        }
        | {
            f"live.la6.streaming.{name}.{q}"
            for name in ("chunk_ms", "first_word_ms", "eou_final_ms")
            for q in ("p50", "p95")
        }
        | {
            "live.committed_word_changes",
            "live.diar.relabels_per_speaker_10min",
            "live.vp.high_precision",
            "live.vp.erasure_ms",
        }
    )
    assert sorted(live - produced - _EXTERNAL) == []
    assert live >= _EXTERNAL


# ---- word identity, first correct, final, UPWR and reference anchoring (plan 6.1 M5) ----------


def _show(utt: int, words: list[tuple[str, float]], **extra: Any) -> dict[str, Any]:
    return {
        "utt": utt,
        "words": [{"w": w, "start": end - 0.1, "end": end} for w, end in words],
        **extra,
    }


def _redecode_rows(events: list[tuple[float, dict[str, Any]]]) -> list[dict[str, Any]]:
    """A parakeet session whose events arrive at the given seconds."""
    rows = [*_frames(0, 12), _event(0, 0, {"type": "ready", "engine": "parakeet", "seq": 0})]
    rows += [_event(0, round(at * 1_000_000), ev) for at, ev in events]
    return rows


def test_a_word_whose_end_moves_is_still_one_word(tmp_path):
    # "Hello" 1.0 becomes "Hello," 1.6 when the comma arrives: one word at index 0, not two.
    rows = _redecode_rows(
        [
            (1.2, {"type": "partial", **_show(1, [("Hello", 1.0)])}),
            (2.0, {"type": "final", "idx": 0, **_show(1, [("Hello,", 1.6)])}),
        ]
    )
    doc = _score(tmp_path, rows)
    prefix = "live.redecode.parakeet.s1"
    assert doc["aggregate"][f"{prefix}.first_word_ms.p50"]["n"] == 1
    # first display: received 1.2 s, the frame holding 1.0 s left at 0.96 s
    assert _value(doc, f"{prefix}.first_word_ms.p50") == pytest.approx(240)
    # first correct = the final itself (the partial's text differed): 2.0 - 1.56
    assert _value(doc, f"{prefix}.first_correct_ms.p50") == pytest.approx(440)
    assert _value(doc, f"{prefix}.final_word_ms.p50") == pytest.approx(440)
    # one shown word changed, over one final word
    assert _value(doc, f"{prefix}.upwr") == pytest.approx(1.0)


def test_a_partials_words_start_at_the_count_already_final(tmp_path):
    rows = _redecode_rows(
        [
            (1.2, {"type": "final", "idx": 0, **_show(1, [("a", 1.0)])}),
            # positions 1 and 2, not 0 and 1
            (2.2, {"type": "partial", **_show(1, [("b", 2.0), ("c", 2.0)])}),
            (3.2, {"type": "partial", **_show(1, [("b", 2.0), ("c", 2.0)])}),
            (4.2, {"type": "final", "idx": 1, **_show(1, [("b", 2.0), ("c", 2.0)])}),
        ]
    )
    doc = _score(tmp_path, rows)
    prefix = "live.redecode.parakeet.s1"
    assert doc["aggregate"][f"{prefix}.first_word_ms.p50"]["n"] == 3
    # b and c were right from their first display: first correct == first display
    assert _value(doc, f"{prefix}.first_correct_ms.p95") == pytest.approx(240)
    assert _value(doc, f"{prefix}.upwr") == 0


def test_a_withdrawn_word_counts_as_a_change_and_first_correct_follows_the_last_change(tmp_path):
    rows = _redecode_rows(
        [
            (1.2, {"type": "partial", **_show(1, [("a", 1.0), ("x", 1.0)])}),
            (2.2, {"type": "partial", **_show(1, [("a", 1.0)])}),  # "x" withdrawn
            (3.2, {"type": "partial", **_show(1, [("a", 1.0), ("b", 3.0)])}),
            (4.2, {"type": "final", "idx": 0, **_show(1, [("a", 1.0), ("b", 3.0)])}),
        ]
    )
    doc = _score(tmp_path, rows)
    prefix = "live.redecode.parakeet.s1"
    assert _value(doc, f"{prefix}.upwr") == pytest.approx(0.5)  # 1 change, 2 final words
    # word 1 first shown as "x" at 1.2 s; correct ("b") from 3.2 s; its end is 3.0 s (frame 2.96)
    assert _value(doc, f"{prefix}.first_correct_ms.p95") == pytest.approx(240)


def test_percentiles_carry_p99_and_n(tmp_path):
    doc = _score(tmp_path, [*_frames(0, 12), *_partials(250)])
    assert doc["aggregate"]["live.streaming.first_word_ms.p99"] == {"value": 250, "n": 10}


def _ref(tmp_path: Path, words: list[tuple[str, float]]) -> Path:
    refs = tmp_path / "refs"
    refs.mkdir()
    doc = {
        "schema": "ot-parity-ref/v1",
        "recording_id": "R1",
        "words": [{"w": w, "start": e - 0.2, "end": e} for w, e in words],
    }
    (refs / "R1.json").write_text(json.dumps(doc))
    return refs


def test_reference_anchoring_measures_from_the_reference_word_end(tmp_path):
    plan = {"sessions": [{"index": 0, "recording_id": "R1", "audio_offset_s": 100.0}]}
    rows = _redecode_rows(
        [
            (2.2, {"type": "partial", **_show(1, [("Hello", 2.0)])}),
            (3.2, {"type": "final", "idx": 0, "eou": True, **_show(1, [("Hello,", 2.6)])}),
            (5.2, {"type": "final", "idx": 1, **_show(1, [("zzz", 5.0)])}),
        ]
    )
    refs = _ref(tmp_path, [("hello", 101.0), ("other", 104.0)])
    run = scorer.load_run(_write_run(tmp_path / "run.jsonl", rows, plan))
    doc = scorer.score(run, ref_dir=refs)
    prefix = "live.redecode.parakeet.s1"
    # reference end 1.0 s in session time: the frame holding it left at 0.96 s
    assert _value(doc, f"{prefix}.first_word_ref_ms.p50") == pytest.approx(1240)
    assert _value(doc, f"{prefix}.final_word_ref_ms.p50") == pytest.approx(2240)
    assert _value(doc, f"{prefix}.ref_match_rate") == pytest.approx(0.5)
    assert doc["aggregate"][f"{prefix}.first_word_ref_ms.p50"]["n"] == 1


# ---- regression on the kept T15 logs (plan 6.1 M5; fixtures trimmed from the M-3/M-4 runs) -----

_KEPT = Path(__file__).resolve().parents[2] / "fixtures" / "live_latency"


def _kept(tmp_path: Path, name: str) -> dict[str, Any]:
    import gzip

    path = tmp_path / name.removesuffix(".gz")
    path.write_bytes(gzip.decompress((_KEPT / name).read_bytes()))
    result: dict[str, Any] = scorer.score(scorer.load_run(path))
    return result


@pytest.mark.parametrize(
    ("name", "prefix", "p50", "p95", "n"),
    [
        ("t15_parakeet_alone.jsonl.gz", "live.redecode.parakeet.s1", 640, 2097, 2378),
        ("t15_nemotron_beside_batch.jsonl.gz", "live.streaming", 841, 1313, 2294),
    ],
)
def test_the_kept_t15_logs_give_the_reviewed_first_display(tmp_path, name, prefix, p50, p95, n):
    agg = _kept(tmp_path, name)["aggregate"]
    assert agg[f"{prefix}.first_word_ms.p50"]["n"] == n
    assert round(agg[f"{prefix}.first_word_ms.p50"]["value"]) == p50
    assert round(agg[f"{prefix}.first_word_ms.p95"]["value"]) == p95


def test_a_frame_sent_late_is_measured_from_when_it_was_due(tmp_path):
    # Every frame left 30 ms after it was due: a late send must not hide those 30 ms.
    frames = [{**f, "due": f["us"], "us": f["us"] + 30_000} for f in _frames(0, 12)]
    doc = _score(tmp_path, [*frames, *_partials(250)])
    assert _value(doc, "live.streaming.first_word_ms.p50") == pytest.approx(250)


def test_a_streaming_run_at_lookahead_6_also_reports_its_rows_under_its_lookahead(tmp_path):
    # `ready` says the tick: 560 ms is lookahead 6 (80 ms encoder frames, 1 + 6 per chunk).
    rows = [*_frames(0, 12), *_partials(250)]
    rows[len(_frames(0, 12))] = _event(
        0, 0, {"type": "ready", "engine": "nvidia_streaming", "tick_ms": 560, "seq": 1}
    )
    doc = _score(tmp_path, rows)
    assert _value(doc, "live.la6.streaming.first_word_ms.p50") == pytest.approx(250)
    assert _value(doc, "live.streaming.first_word_ms.p50") == pytest.approx(250)
    one = [*_frames(0, 12), *_partials(250)]
    one[len(_frames(0, 12))] = _event(
        0, 0, {"type": "ready", "engine": "nvidia_streaming", "tick_ms": 160, "seq": 1}
    )
    assert not any(".la" in k for k in _score(tmp_path, one)["aggregate"])
