"""Parity scorers (#880): schemas, NXT reference builders, ASR and diarization metrics.

The scorers are the regression gate for the Rust rewrite, so every expected value below is
derived by hand in the test docstring and, where a library computes the same quantity, the
test also cross-checks against that library on the identical input.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[4]
_SCRIPTS_DIR = _REPO_ROOT / "scripts" / "bench"
_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "parity"

if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import score_asr_parity
import score_diar_parity
from parity import ami_nxt
from parity import asr_metrics
from parity import build_word_refs
from parity import diar_metrics
from parity import icsi_nxt
from parity import schema


def _ref_doc(words: list[dict[str, Any]], **over: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "schema": "ot-parity-ref/v1",
        "recording_id": "REC1",
        "corpus": "ami",
        "words": words,
        "turns_rttm": "REC1.rttm",
        "scored_region": [0.0, 100.0],
    }
    doc.update(over)
    return doc


def _hyp_doc(words: list[dict[str, Any]], **over: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "schema": "ot-parity-hyp/v1",
        "recording_id": "REC1",
        "system": "unit",
        "system_meta": {},
        "audio_sha256": None,
        "duration_s": 100.0,
        "words": words,
        "turns": [],
    }
    doc.update(over)
    return doc


# --------------------------------------------------------------------------------------------
# Schemas
# --------------------------------------------------------------------------------------------


def test_reference_roundtrip_keeps_null_times() -> None:
    """A reference word with ``start: null`` loads as an untimed word, not an error."""
    doc = _ref_doc(
        [
            {"w": "okay", "start": 1.2, "end": 1.49, "speaker": "FEE005"},
            {"w": "um", "start": None, "end": None, "speaker": "FEE005"},
        ]
    )
    ref = schema.parse_reference(doc)
    assert [w.start for w in ref.words] == [1.2, None]
    assert ref.scored_region == (0.0, 100.0)


@pytest.mark.parametrize(
    ("mutate", "needle"),
    [
        (lambda d: d.update(schema="ot-parity-ref/v2"), "schema"),
        (lambda d: d.update(scored_region=[5.0, 5.0]), "scored_region"),
        (lambda d: d["words"].append({"w": "x", "start": 2.0, "end": 1.0, "speaker": "A"}), "end"),
        (
            lambda d: d["words"].append({"w": "x", "start": "1", "end": 2.0, "speaker": "A"}),
            "start",
        ),
        (lambda d: d.pop("turns_rttm"), "turns_rttm"),
    ],
)
def test_reference_rejects_malformed_documents(mutate: Any, needle: str) -> None:
    doc = _ref_doc([{"w": "a", "start": 0.0, "end": 1.0, "speaker": "A"}])
    mutate(doc)
    with pytest.raises(schema.SchemaError, match=needle):
        schema.parse_reference(doc)


def test_hypothesis_requires_times_and_sorts_by_start() -> None:
    """Hypothesis words must be timed; the loader orders them by start so alignment is stable."""
    doc = _hyp_doc(
        [
            {"w": "b", "start": 2.0, "end": 2.5, "speaker": "S1", "p": 0.9},
            {"w": "a", "start": 1.0, "end": 1.5, "speaker": "S0"},
        ]
    )
    hyp = schema.parse_hypothesis(doc)
    assert [w.w for w in hyp.words] == ["a", "b"]

    doc["words"].append({"w": "c", "start": None, "end": None, "speaker": "S0"})
    with pytest.raises(schema.SchemaError, match="start"):
        schema.parse_hypothesis(doc)


def test_hypothesis_rejects_wrong_schema_tag() -> None:
    with pytest.raises(schema.SchemaError, match="schema"):
        schema.parse_hypothesis(_hyp_doc([], schema="ot-parity-ref/v1"))


# --------------------------------------------------------------------------------------------
# NXT reference builders
# --------------------------------------------------------------------------------------------


def _w(w: str, start: float | None, end: float | None, spk: str) -> dict[str, Any]:
    return {"w": w, "start": start, "end": end, "speaker": spk}


def test_ami_nxt_parser_fixture() -> None:
    """Two AMI channels (A=FEE001, B=MEE002), ten words, punctuation and a cough dropped.

    Hand derivation from ``fixtures/parity/ami``: A says "Hello there" (0.10-0.70), "Okay so
    wha-" (3.00-3.90, ``trunc`` adds the hyphen) and "Yes" (5.00-5.20); B says "Right I've got
    it" (1.00-1.90). The ``.`` ``,`` nodes (``punc="true"``) and the ``<vocalsound>`` carry no
    word, so the reference is the 10 words ordered by start time across both speakers.
    """
    ref = ami_nxt.build_reference(
        "TST1000", _FIXTURES / "ami", turns_rttm="ami/references/TST1000.rttm", duration_s=6.0
    )
    assert ref == _ref_doc(
        [
            _w("Hello", 0.10, 0.40, "FEE001"),
            _w("there", 0.40, 0.70, "FEE001"),
            _w("Right", 1.00, 1.30, "MEE002"),
            _w("I've", 1.30, 1.50, "MEE002"),
            _w("got", 1.50, 1.70, "MEE002"),
            _w("it", 1.70, 1.90, "MEE002"),
            _w("Okay", 3.00, 3.30, "FEE001"),
            _w("so", 3.30, 3.60, "FEE001"),
            _w("wha-", 3.60, 3.90, "FEE001"),
            _w("Yes", 5.00, 5.20, "FEE001"),
        ],
        recording_id="TST1000",
        turns_rttm="ami/references/TST1000.rttm",
        scored_region=[0.0, 6.0],
    )
    schema.parse_reference(ref)


def test_icsi_nxt_parser_fixture() -> None:
    """ICSI: participant ids come from the segments, clitics and hyphens are re-joined.

    Hand derivation from ``fixtures/parity/icsi``: channel A (participant mn001) says "We 're
    going , um" then "fine"; channel B (participant fe002) says "Yes - sir". ``'re`` is a
    clitic token and re-attaches to "We" (``We're`` 1.00-1.40); the ``CM`` comma is dropped; the
    ``HYPH`` token glues its neighbours ("Yes-sir" 2.00-2.70); "um" has no times so it is kept
    with ``start: null`` and sorts directly after its predecessor "going".
    """
    ref = icsi_nxt.build_reference(
        "TST001", _FIXTURES / "icsi", turns_rttm="icsi/references/TST001.rttm", duration_s=5.0
    )
    assert ref["words"] == [
        _w("We're", 1.00, 1.40, "mn001"),
        _w("going", 1.40, 1.80, "mn001"),
        _w("um", None, None, "mn001"),
        _w("Yes-sir", 2.00, 2.70, "fe002"),
        _w("fine", 4.00, 4.50, "mn001"),
    ]
    assert ref["corpus"] == "icsi"
    assert ref["scored_region"] == [0.0, 5.0]
    schema.parse_reference(ref)


def test_nxt_builders_are_deterministic(tmp_path: Path) -> None:
    first = json.dumps(
        ami_nxt.build_reference("TST1000", _FIXTURES / "ami", turns_rttm="x.rttm", duration_s=6.0)
    )
    second = json.dumps(
        ami_nxt.build_reference("TST1000", _FIXTURES / "ami", turns_rttm="x.rttm", duration_s=6.0)
    )
    assert first == second


def test_reference_doc_drops_end_before_start() -> None:
    """EN2006a has one word timed 2162.31 -> 2160.39; the builder nulls that end, keeps the start."""
    from parity import nxt_words

    doc = nxt_words.reference_doc(
        "REC1",
        "ami",
        [_w("do", 2162.31, 2160.39, "A"), _w("you", 2162.39, 2162.45, "A")],
        "r.rttm",
        3000.0,
    )
    assert doc["words"][0] == _w("do", 2162.31, None, "A")
    assert doc["words"][1] == _w("you", 2162.39, 2162.45, "A")
    schema.parse_reference(doc)


# --------------------------------------------------------------------------------------------
# ASR metrics
# --------------------------------------------------------------------------------------------

_TEXT = [
    "alpha",
    "bravo",
    "charlie",
    "delta",
    "echo",
    "foxtrot",
    "golf",
    "hotel",
    "india",
    "juliet",
]


def _base_ref(n: int = 10) -> list[dict[str, Any]]:
    """Ten words, word i at [0.5 i, 0.5 i + 0.3]; speaker A for words 0-4, B for words 5-9."""
    return [_w(_TEXT[i], 0.5 * i, 0.5 * i + 0.3, "A" if i < n // 2 else "B") for i in range(n)]


def _hyp_from(
    ref_words: list[dict[str, Any]],
    *,
    shift: Any = 0.0,
    labels: dict[str, str] | None = None,
    swap: tuple[int, ...] = (),
) -> list[dict[str, Any]]:
    """Hypothesis copy of ``ref_words``: start/end moved by ``shift(i)`` seconds.

    Speakers are renamed through ``labels`` (default A->S0, B->S1); indices in ``swap`` get the
    other speaker's label.
    """
    labels = labels or {"A": "S0", "B": "S1"}
    other = {"S0": "S1", "S1": "S0"}
    shift_fn = shift if callable(shift) else (lambda _i: shift)
    out = []
    for i, w in enumerate(ref_words):
        spk = labels[w["speaker"]]
        out.append(
            {
                "w": w["w"],
                "start": w["start"] + shift_fn(i),
                "end": w["end"] + shift_fn(i),
                "speaker": other[spk] if i in swap else spk,
            }
        )
    return out


def _count(
    ref_words: list[dict[str, Any]], hyp_words: list[dict[str, Any]], **hyp_over: Any
) -> Any:
    ref = schema.parse_reference(_ref_doc(ref_words))
    hyp = schema.parse_hypothesis(_hyp_doc(hyp_words, **hyp_over))
    return asr_metrics.count_recording(ref, hyp)


def _metrics(ref_words: list[dict[str, Any]], hyp_words: list[dict[str, Any]], **over: Any) -> Any:
    return asr_metrics.summarize([_count(ref_words, hyp_words, **over)])


def test_identical_hyp_scores_perfect() -> None:
    """Identical words, times and (renamed) speakers: every error metric is 0, every share 1."""
    ref = _base_ref()
    m = _metrics(ref, _hyp_from(ref))
    for key in (
        "wer",
        "cpwer",
        "wser",
        "word_start_median_abs_s",
        "word_start_p90_abs_s",
        "word_end_median_abs_s",
    ):
        assert m[key]["value"] == 0.0, key
    assert m["pct_start_within_100ms"]["value"] == 1.0
    assert m["pct_start_within_200ms"]["value"] == 1.0
    assert m["word_match_rate"]["value"] == 1.0
    assert m["wer"]["n"] == 10


def test_shifted_word_list_is_detected() -> None:
    """The #880 acceptance test: a hypothesis shifted by +150 ms must read as shifted.

    Every hyp word is exactly +0.150 s from its reference word, so by hand: median |Δstart| =
    p90 = 0.150; the share within 100 ms is 0 of 10 = 0.0 and within 200 ms is 10 of 10 = 1.0;
    the signed median (bias) is +0.150; after subtracting that bias every delta is 0, so the
    corrected median is 0.0 and the corrected share within 100 ms is 1.0. Words and speakers are
    untouched, so WER and WSER stay 0.
    """
    ref = _base_ref()
    m = _metrics(ref, _hyp_from(ref, shift=0.150))
    assert m["word_start_median_abs_s"]["value"] == pytest.approx(0.150)
    assert m["word_start_p90_abs_s"]["value"] == pytest.approx(0.150)
    assert m["word_end_median_abs_s"]["value"] == pytest.approx(0.150)
    assert m["pct_start_within_100ms"]["value"] == 0.0
    assert m["pct_start_within_200ms"]["value"] == 1.0
    assert m["word_start_bias_s"]["value"] == pytest.approx(0.150)
    assert m["word_start_bias_corrected_median_abs_s"]["value"] == pytest.approx(0.0)
    assert m["pct_start_bias_corrected_within_100ms"]["value"] == 1.0
    assert m["wer"]["value"] == 0.0
    assert m["wser"]["value"] == 0.0


def test_timing_percentiles_match_hand_computation() -> None:
    """Word i is late by 0.03 i s (i = 0..9), so |Δ| = [0, .03, .06, ..., .27].

    Median = (0.12 + 0.15) / 2 = 0.135. p90 is linear interpolation at index 0.9 * 9 = 8.1,
    i.e. 0.24 + 0.1 * (0.27 - 0.24) = 0.243 (numpy's default method). Within 100 ms (<= 0.10):
    i = 0..3, so 4/10; within 200 ms (<= 0.20): i = 0..6, so 7/10. Bias = signed median = 0.135;
    |Δ - 0.135| sorts to [.015,.015,.045,.045,.075,.075,.105,.105,.135,.135], median 0.075.
    """
    ref = _base_ref()
    m = _metrics(ref, _hyp_from(ref, shift=lambda i: 0.03 * i))
    assert m["word_start_median_abs_s"]["value"] == pytest.approx(0.135)
    assert m["word_start_p90_abs_s"]["value"] == pytest.approx(0.243)
    assert m["pct_start_within_100ms"]["value"] == pytest.approx(0.4)
    assert m["pct_start_within_200ms"]["value"] == pytest.approx(0.7)
    assert m["word_start_bias_s"]["value"] == pytest.approx(0.135)
    assert m["word_start_bias_corrected_median_abs_s"]["value"] == pytest.approx(0.075)
    import numpy as np

    assert m["word_start_p90_abs_s"]["value"] == pytest.approx(
        float(np.percentile([0.03 * i for i in range(10)], 90))
    )


def test_wer_counts_substitution_and_insertion_after_normalising() -> None:
    """ref "The cat sat, on the mat." vs hyp "the cat sit on the big mat".

    Normalisation (lowercase, punctuation stripped) makes the first words identical. The edit
    distance is 1 substitution (sat -> sit) + 1 insertion (big) = 2 errors over 6 reference words
    = 0.333333; cross-checked against meeteval on the same normalised strings.
    """
    ref = [
        _w(t, 0.5 * i, 0.5 * i + 0.3, "A")
        for i, t in enumerate(["The", "cat", "sat,", "on", "the", "mat."])
    ]
    hyp_text = ["the", "cat", "sit", "on", "the", "big", "mat"]
    hyp = [
        {"w": t, "start": 0.5 * i, "end": 0.5 * i + 0.3, "speaker": "S0"}
        for i, t in enumerate(hyp_text)
    ]
    m = _metrics(ref, hyp)
    assert m["wer"]["value"] == pytest.approx(2 / 6)
    assert m["wer"]["n"] == 6
    from meeteval.wer import siso_word_error_rate

    lib = siso_word_error_rate("the cat sat on the mat", "the cat sit on the big mat")
    assert (lib.errors, lib.length) == (2, 6)


def test_edit_counts_split_the_wer_into_insertions_deletions_and_substitutions() -> None:
    """ref "a b c d e f" vs hyp "a x c e f g h": b->x is 1 substitution, d is 1 deletion, g and h
    are 2 insertions; 4 errors over 6 reference words, and the three rates sum to the WER."""
    ref = [_w(t, 0.5 * i, 0.5 * i + 0.3, "A") for i, t in enumerate("abcdef")]
    hyp = [
        {"w": t, "start": 0.5 * i, "end": 0.5 * i + 0.3, "speaker": "S0"}
        for i, t in enumerate("axcefgh")
    ]
    m = _metrics(ref, hyp)
    assert m["insertion_rate"]["value"] == pytest.approx(2 / 6)
    assert m["deletion_rate"]["value"] == pytest.approx(1 / 6)
    assert m["substitution_rate"]["value"] == pytest.approx(1 / 6)
    assert m["insertion_rate"]["n"] == 6
    parts = sum(m[k]["value"] for k in ("insertion_rate", "deletion_rate", "substitution_rate"))
    assert parts == pytest.approx(m["wer"]["value"])


def test_edit_counts_pool_by_reference_words_not_by_averaging_rates() -> None:
    ref1, ref2 = _base_ref(), _base_ref(5)
    hyp1 = _hyp_from(ref1) + [{**_hyp_from(ref1)[0], "w": "extra", "start": 9.0, "end": 9.3}]
    agg = asr_metrics.summarize([_count(ref1, hyp1), _count(ref2, _hyp_from(ref2))])
    assert agg["insertion_rate"]["value"] == pytest.approx(1 / 15)
    assert agg["deletion_rate"]["value"] == 0.0


def test_speaker_swap_raises_wser_not_wer() -> None:
    """Swap the speaker label on words 0, 1, 5 and 6 (4 of 10); words and times are unchanged.

    WER is 0 (same words). WSER: ref A has 3 words under hyp S0 and 2 under S1, ref B 2 under S0
    and 3 under S1; the best one-to-one mapping is the identity (3 + 3 = 6 correct), so WSER =
    4/10. cpWER: hyp S0 = "charlie delta echo foxtrot golf", hyp S1 = "alpha bravo hotel india
    juliet"; identity mapping costs 4 (ref A vs S0: delete alpha bravo, insert foxtrot golf) + 2
    (ref B vs S1: foxtrot golf -> alpha bravo) = 6 of 10 = 0.6; the crossed mapping costs 8.
    """
    ref = _base_ref()
    hyp = _hyp_from(ref, swap=(0, 1, 5, 6))
    m = _metrics(ref, hyp)
    assert m["wer"]["value"] == 0.0
    assert m["wser"]["value"] == pytest.approx(0.4)
    assert m["cpwer"]["value"] == pytest.approx(0.6)

    from meeteval.wer import cp_word_error_rate

    by_spk = lambda words, key: {  # noqa: E731 - tiny local grouping helper
        s: " ".join(w["w"] for w in words if w["speaker"] == s)
        for s in {w["speaker"] for w in words}
    }
    lib = cp_word_error_rate(by_spk(ref, "speaker"), by_spk(hyp, "speaker"))
    assert lib.error_rate == pytest.approx(0.6)


def test_untimed_words_reduce_coverage_not_error() -> None:
    """Half the reference words have ``start: null``: coverage is 0.5, timing uses the other half.

    Words 0, 2, 4, 6, 8 are untimed. The 5 timed words are 0.05 s late, so on those the median
    |Δstart| is 0.05 with n = 5 and timed_coverage = 5 matched-and-timed / 10 matched = 0.5.
    The untimed words still count for WER (0) because their text matches.
    """
    ref = _base_ref()
    hyp = _hyp_from(ref, shift=0.05)
    for i in (0, 2, 4, 6, 8):
        ref[i]["start"] = None
    m = _metrics(ref, hyp)
    assert m["word_start_median_abs_s"]["value"] == pytest.approx(0.05)
    assert m["word_start_median_abs_s"]["n"] == 5
    assert m["word_start_median_abs_s"]["timed_coverage"] == 0.5
    assert m["wer"]["value"] == 0.0
    assert m["wer"]["n"] == 10


def test_asr_scores_only_the_hypothesis_audio() -> None:
    """The crop trap for words: a 20 s reference against a hypothesis covering the first 10 s.

    Reference words 0-4 sit in [0, 2.8], 5-9 in [2.5, 4.8] (all inside 10 s), so extend: words
    10-19 at 10 + 0.5 k. A hypothesis of words 0-9 with duration_s 10 scores WER 0 on the
    10 in-region words; uncropped it would miss 10 of 20 words (0.5).
    """
    ref = [_w(f"w{i}", 1.0 * i, 1.0 * i + 0.5, "A") for i in range(20)]
    hyp = [{**w, "speaker": "S0"} for w in ref[:10]]
    cropped = _metrics(ref, hyp, duration_s=10.0)
    assert cropped["wer"]["value"] == 0.0
    assert cropped["wer"]["n"] == 10
    uncropped = _metrics(ref, hyp, duration_s=None)
    assert uncropped["wer"]["value"] == pytest.approx(0.5)


def test_aggregate_pools_errors_instead_of_averaging_rates() -> None:
    """Recording 1: 10 words, 1 error. Recording 2: 5 words, 1 error.

    Pooled WER = 2 / 15 = 0.133333; the mean of the two rates would be (0.1 + 0.2) / 2 = 0.15.
    """
    ref1 = _base_ref()
    hyp1 = _hyp_from(ref1)
    hyp1[3] = {**hyp1[3], "w": "wrong"}
    ref2 = _base_ref(5)
    hyp2 = _hyp_from(ref2)
    hyp2[1] = {**hyp2[1], "w": "wrong"}
    counts = [_count(ref1, hyp1), _count(ref2, hyp2)]
    agg = asr_metrics.summarize(counts)
    assert agg["wer"]["value"] == pytest.approx(2 / 15)
    assert agg["wer"]["n"] == 15


# --------------------------------------------------------------------------------------------
# ASR CLI
# --------------------------------------------------------------------------------------------


def _write_inputs(tmp_path: Path, shift: float = 0.0) -> tuple[Path, Path]:
    ref_words = _base_ref()
    hyp_dir, ref_dir = tmp_path / "hyp", tmp_path / "ref"
    hyp_dir.mkdir()
    ref_dir.mkdir()
    (ref_dir / "REC1.json").write_text(json.dumps(_ref_doc(ref_words)))
    (hyp_dir / "REC1.json").write_text(json.dumps(_hyp_doc(_hyp_from(ref_words, shift=shift))))
    return hyp_dir, ref_dir


def test_determinism(tmp_path: Path) -> None:
    """Two runs on the same inputs write byte-identical files."""
    hyp_dir, ref_dir = _write_inputs(tmp_path, shift=0.0123)
    outs = [tmp_path / "a.json", tmp_path / "b.json"]
    for out in outs:
        rc = score_asr_parity.main(
            ["--hyp", str(hyp_dir), "--ref", str(ref_dir), "--out", str(out)]
        )
        assert rc == 0
    assert outs[0].read_bytes() == outs[1].read_bytes()
    doc = json.loads(outs[0].read_text())
    assert doc["schema"] == "ot-parity-score/v1"
    assert doc["kind"] == "asr"
    assert doc["aggregate"]["word_start_median_abs_s"]["value"] == pytest.approx(0.0123)
    assert doc["recordings"]["REC1"]["wer"]["value"] == 0.0


def test_asr_cli_rejects_a_recording_without_a_reference(tmp_path: Path) -> None:
    hyp_dir, ref_dir = _write_inputs(tmp_path)
    rc = score_asr_parity.main(
        [
            "--hyp",
            str(hyp_dir),
            "--ref",
            str(ref_dir),
            "--out",
            str(tmp_path / "o.json"),
            "--recordings",
            "NOPE",
        ]
    )
    assert rc == 2
    assert not (tmp_path / "o.json").exists()


# --------------------------------------------------------------------------------------------
# Diarization metrics
# --------------------------------------------------------------------------------------------

_KARPATHY = build_word_refs.KARPATHY_DIR


def _turn(start: float, end: float, speaker: str) -> dict[str, Any]:
    return {"start": start, "end": end, "speaker": speaker}


def _write_rttm(path: Path, turns: list[tuple[float, float, str]]) -> Path:
    lines = [f"SPEAKER REC1 1 {s:.3f} {e - s:.3f} <NA> <NA> {spk} <NA> <NA>" for s, e, spk in turns]
    path.write_text("\n".join(lines) + "\n")
    return path


def _diar_counts(
    tmp_path: Path,
    ref_turns: list[tuple[float, float, str]],
    hyp_turns: list[dict[str, Any]],
    *,
    region: tuple[float, float],
    duration_s: float | None,
    crop: bool = True,
) -> Any:
    rttm = _write_rttm(tmp_path / "REC1.rttm", ref_turns)
    ref = schema.parse_reference(_ref_doc([], turns_rttm=str(rttm), scored_region=list(region)))
    hyp = schema.parse_hypothesis(_hyp_doc([], turns=hyp_turns, duration_s=duration_s))
    return diar_metrics.count_recording(ref, hyp, [], crop=crop)


_REF_AB = [(0.0, 10.0, "A"), (10.0, 20.0, "B")]


def test_identical_turns_score_zero_der_and_jer(tmp_path: Path) -> None:
    counts = _diar_counts(
        tmp_path,
        _REF_AB,
        [_turn(0, 10, "x"), _turn(10, 20, "y")],
        region=(0.0, 20.0),
        duration_s=20.0,
    )
    m = diar_metrics.summarize([counts])
    assert m["der_collar_0"]["value"] == 0.0
    assert m["der_collar_0.25"]["value"] == 0.0
    assert m["jer"]["value"] == 0.0
    assert m["der_collar_0"]["n"] == 20.0


def test_missed_speech_der_and_jer_match_hand_computation(tmp_path: Path) -> None:
    """Ref A 0-10, B 10-20; hyp x 0-10, y 10-18 (the last 2 s of B are missed).

    Collar 0: reference speech 20 s, 2 s missed, nothing else, DER = 2/20 = 0.1. JER: speaker A
    Jaccard error 0 (10/10 overlap); speaker B 1 - 8/10 = 0.2; JER is their mean 0.1.
    Collar 0.25 (pyannote: 0.125 s each side of every reference boundary, so 0.5 s removed in all:
    0-0.125, 9.875-10.125, 19.875-20): scored speech 19.5 s; missed 18-19.875 = 1.875 s, so
    DER = 1.875/19.5 = 0.096154. Cross-checked with pyannote.metrics called directly.
    """
    counts = _diar_counts(
        tmp_path,
        _REF_AB,
        [_turn(0, 10, "x"), _turn(10, 18, "y")],
        region=(0.0, 20.0),
        duration_s=20.0,
    )
    m = diar_metrics.summarize([counts])
    assert m["der_collar_0"]["value"] == pytest.approx(0.1)
    assert m["der_collar_0_missed"]["value"] == pytest.approx(0.1)
    assert m["der_collar_0_false_alarm"]["value"] == 0.0
    assert m["der_collar_0_confusion"]["value"] == 0.0
    assert m["der_collar_0.25"]["value"] == pytest.approx(1.875 / 19.5)
    assert m["der_collar_0.25"]["n"] == pytest.approx(19.5)
    assert m["jer"]["value"] == pytest.approx(0.1)

    from pyannote.core import Annotation
    from pyannote.core import Segment
    from pyannote.metrics.diarization import DiarizationErrorRate

    ref, hyp = Annotation(), Annotation()
    for s, e, spk in _REF_AB:
        ref[Segment(s, e)] = spk
    hyp[Segment(0, 10)] = "x"
    hyp[Segment(10, 18)] = "y"
    assert DiarizationErrorRate(collar=0.25)(ref, hyp) == pytest.approx(1.875 / 19.5)


def test_one_speaker_for_two_is_confusion_and_jer_penalised(tmp_path: Path) -> None:
    """Hyp labels all 20 s as one speaker: nothing missed, 10 s confused, DER = 10/20 = 0.5.

    JER: the single hyp speaker can map to only one reference speaker. For that one the Jaccard
    is 10/20 so error 0.5; the other has no partner, error 1.0; JER = (0.5 + 1.0) / 2 = 0.75.
    """
    counts = _diar_counts(
        tmp_path, _REF_AB, [_turn(0, 20, "x")], region=(0.0, 20.0), duration_s=20.0
    )
    m = diar_metrics.summarize([counts])
    assert m["der_collar_0"]["value"] == pytest.approx(0.5)
    assert m["der_collar_0_confusion"]["value"] == pytest.approx(0.5)
    assert m["der_collar_0_missed"]["value"] == 0.0
    assert m["jer"]["value"] == pytest.approx(0.75)


def test_crop_trap(tmp_path: Path) -> None:
    """A reference twice as long as the hypothesis audio: DER 0.5 uncropped, 0 cropped.

    Reference A 0-100 and B 100-200 (200 s of speech); the hypothesis labels only the first
    100 s, correctly, and its audio is 100 s long. Uncropped, the 100 s of B reads as missed:
    100/200 = 0.5. Cropped to the hypothesis audio ([0, 100]) both sides agree: DER 0.
    """
    ref_turns = [(0.0, 100.0, "A"), (100.0, 200.0, "B")]
    hyp_turns = [_turn(0, 100, "x")]
    kwargs: dict[str, Any] = {"region": (0.0, 200.0), "duration_s": 100.0}
    uncropped = diar_metrics.summarize(
        [_diar_counts(tmp_path, ref_turns, hyp_turns, crop=False, **kwargs)]
    )
    cropped = diar_metrics.summarize([_diar_counts(tmp_path, ref_turns, hyp_turns, **kwargs)])
    assert uncropped["der_collar_0"]["value"] == pytest.approx(0.5)
    assert cropped["der_collar_0"]["value"] == 0.0
    assert cropped["der_collar_0"]["n"] == pytest.approx(100.0)


def test_diar_aggregate_pools_seconds(tmp_path: Path) -> None:
    """Recording 1 is the 2 s-missed case (DER 0.1 over 20 s); recording 2 is perfect over 10 s.

    Pooled DER = 2 / 30 = 0.066667 (the mean of 0.1 and 0 would be 0.05).
    """
    first = _diar_counts(
        tmp_path,
        _REF_AB,
        [_turn(0, 10, "x"), _turn(10, 18, "y")],
        region=(0.0, 20.0),
        duration_s=20.0,
    )
    second = _diar_counts(
        tmp_path, [(0.0, 10.0, "A")], [_turn(0, 10, "x")], region=(0.0, 10.0), duration_s=10.0
    )
    agg = diar_metrics.summarize([first, second])
    assert agg["der_collar_0"]["value"] == pytest.approx(2 / 30)
    assert agg["der_collar_0"]["n"] == pytest.approx(30.0)


def test_rttm_speaker_labels_with_spaces_stay_distinct(tmp_path: Path) -> None:
    """ "Andrej Karpathy" and "Andrej Smith" would collapse to one speaker if only field 8 were read."""
    ref_turns = [(0.0, 10.0, "Andrej Karpathy"), (10.0, 20.0, "Andrej Smith")]
    counts = _diar_counts(
        tmp_path,
        ref_turns,
        [_turn(0, 10, "x"), _turn(10, 20, "y")],
        region=(0.0, 20.0),
        duration_s=20.0,
    )
    m = diar_metrics.summarize([counts])
    assert m["der_collar_0"]["value"] == 0.0
    assert m["jer"]["n"] == 2.0


def test_diar_cli_is_deterministic_and_rejects_missing_rttm(tmp_path: Path) -> None:
    rttm = _write_rttm(tmp_path / "REC1.rttm", _REF_AB)
    hyp_dir, ref_dir = tmp_path / "hyp", tmp_path / "ref"
    hyp_dir.mkdir()
    ref_dir.mkdir()
    turns = [_turn(0, 10, "x"), _turn(10, 18, "y")]
    (hyp_dir / "REC1.json").write_text(json.dumps(_hyp_doc([], turns=turns, duration_s=20.0)))
    # relative turns_rttm: found next to the reference JSON
    (ref_dir / "REC1.json").write_text(
        json.dumps(_ref_doc([], turns_rttm="REC1.rttm", scored_region=[0.0, 20.0]))
    )
    (ref_dir / "REC1.rttm").write_text(rttm.read_text())
    outs = [tmp_path / "a.json", tmp_path / "b.json"]
    for out in outs:
        args = ["--hyp", str(hyp_dir), "--ref", str(ref_dir), "--out", str(out)]
        assert score_diar_parity.main([*args, "--rttm-root", str(tmp_path / "nowhere")]) == 0
    assert outs[0].read_bytes() == outs[1].read_bytes()
    doc = json.loads(outs[0].read_text())
    assert doc["kind"] == "diar"
    assert doc["aggregate"]["der_collar_0"]["value"] == pytest.approx(0.1)
    assert doc["regions"]["REC1"] == [0.0, 20.0]

    (ref_dir / "REC1.rttm").unlink()
    missing = ["--hyp", str(hyp_dir), "--ref", str(ref_dir), "--out", str(tmp_path / "c.json")]
    assert score_diar_parity.main([*missing, "--rttm-root", str(tmp_path / "nowhere")]) == 2


@pytest.mark.skipif(
    not (_KARPATHY / "reference.rttm").is_file(),
    reason="needs the Karpathy reference.rttm in the git-ignored local benchmark/ data "
    "(local dev data, never shipped)",
)
def test_karpathy_clip_scores_perfect_when_cropped_and_catastrophic_when_not(
    tmp_path: Path,
) -> None:
    """The real trap: reference.rttm labels 3,989 s, the clip is the first 600 s.

    A hypothesis equal to the reference over the clip scores DER 0 once cropped to 600 s; the same
    hypothesis scored over the whole reference loses ~85% of the speech as missed.
    """
    from rttm_io import read_rttm

    ann = read_rttm(_KARPATHY / "reference.rttm")
    hyp_turns = [
        _turn(seg.start, min(seg.end, 600.0), label)
        for seg, _, label in ann.itertracks(yield_label=True)
        if seg.start < 600.0
    ]
    base: dict[str, Any] = {
        "ref_turns": [(s.start, s.end, label) for s, _, label in ann.itertracks(yield_label=True)],
        "hyp_turns": hyp_turns,
    }
    ref_end = max(end for _, end, _ in base["ref_turns"])
    kwargs: dict[str, Any] = {"region": (0.0, ref_end), "duration_s": 600.0}
    cropped = diar_metrics.summarize([_diar_counts(tmp_path, crop=True, **base, **kwargs)])
    uncropped = diar_metrics.summarize([_diar_counts(tmp_path, crop=False, **base, **kwargs)])
    assert cropped["der_collar_0"]["value"] == pytest.approx(0.0, abs=1e-6)
    assert uncropped["der_collar_0"]["value"] > 0.8
