"""Scorer options the paper needs: word-derived reference turns and the Whisper normaliser.

Both are options on the existing parity scorers (plan sections 4.1 and 4.3), not new scorers; the
defaults stay byte-identical, which test_parity_scorers.py keeps pinned.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

_SCRIPTS_DIR = Path(__file__).resolve().parents[3] / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import score_asr_parity
import score_diar_parity
from parity import asr_metrics
from parity import diar_metrics
from parity import schema

_PINNED_SHA256 = "6607f948be9824d2e1b2fa2223cd94c06c45afa4e05ea0e3d5e1f2bdffde2465"


def _w(text: str, start: float | None, end: float | None, speaker: str) -> dict[str, Any]:
    return {"w": text, "start": start, "end": end, "speaker": speaker}


def _ref(words: list[dict[str, Any]], rttm: str = "REC1.rttm") -> schema.Reference:
    return schema.parse_reference(
        {
            "schema": "ot-parity-ref/v1",
            "recording_id": "REC1",
            "corpus": "ami",
            "words": words,
            "turns_rttm": rttm,
            "scored_region": [0.0, 30.0],
        }
    )


def _hyp(
    words: list[dict[str, Any]] | None = None, turns: list[dict[str, Any]] | None = None
) -> schema.Hypothesis:
    return schema.parse_hypothesis(
        {
            "schema": "ot-parity-hyp/v1",
            "recording_id": "REC1",
            "system": "unit",
            "system_meta": {},
            "audio_sha256": None,
            "duration_s": 30.0,
            "words": words or [],
            "turns": turns or [],
        }
    )


# A speaks 0-2 s, pauses 2 s (an NXT segment would cover it), speaks 4-6 s; B speaks 10-12 s.
_REF_WORDS = [
    _w("one", 0.0, 1.0, "A"),
    _w("two", 1.0, 2.0, "A"),
    _w("three", 4.0, 5.0, "A"),
    _w("four", 5.0, 6.0, "A"),
    _w("five", 10.0, 12.0, "B"),
]
_SEGMENT_RTTM = "SPEAKER REC1 1 0.000 6.000 <NA> <NA> A <NA> <NA>\nSPEAKER REC1 1 10.000 2.000 <NA> <NA> B <NA> <NA>\n"
_TURNS = [
    {"start": 0.0, "end": 2.0, "speaker": "x"},
    {"start": 4.0, "end": 6.0, "speaker": "x"},
    {"start": 10.0, "end": 12.0, "speaker": "y"},
]


def test_words_reference_does_not_count_the_pause_inside_a_segment(tmp_path: Path) -> None:
    """The hypothesis is silent in the 2-4 s pause inside A's segment.

    Segment RTTM: A 0-6 s + B 10-12 s = 8 s of reference speech, 2 s of it missed (0.25).
    Word turns: A 0-2 and 4-6 s + B 10-12 s = 6 s, nothing missed.
    """
    (tmp_path / "REC1.rttm").write_text(_SEGMENT_RTTM)
    ref, hyp = _ref(_REF_WORDS), _hyp(turns=_TURNS)
    by_rttm = diar_metrics.summarize([diar_metrics.count_recording(ref, hyp, [tmp_path])])
    by_words = diar_metrics.summarize(
        [diar_metrics.count_recording(ref, hyp, [tmp_path], ref_turns="words")]
    )
    assert by_rttm["der_collar_0"]["n"] == pytest.approx(8.0)
    assert by_rttm["der_collar_0_missed"]["value"] == pytest.approx(2.0 / 8.0)
    assert by_words["der_collar_0"]["n"] == pytest.approx(6.0)
    assert by_words["der_collar_0"]["value"] == pytest.approx(0.0)
    assert by_words["jer"]["value"] == pytest.approx(0.0)


def test_words_reference_merges_touching_words_of_one_speaker_only() -> None:
    ref = _ref(_REF_WORDS)
    ann = diar_metrics.words_annotation(ref, "REC1")
    spans = sorted(
        (round(s.start, 3), round(s.end, 3), lab) for s, _, lab in ann.itertracks(yield_label=True)
    )
    assert spans == [(0.0, 2.0, "A"), (4.0, 6.0, "A"), (10.0, 12.0, "B")]


def test_words_reference_needs_labelled_timed_words() -> None:
    ref = _ref([_w("one", None, None, "A")])
    with pytest.raises(ValueError, match="no timed, speaker-labelled reference words"):
        diar_metrics.words_annotation(ref, "REC1")


def test_unknown_ref_turns_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="ref_turns"):
        diar_metrics.count_recording(_ref(_REF_WORDS), _hyp(), [tmp_path], ref_turns="nxt")


def test_cli_records_ref_turns_option_only_when_not_default(tmp_path: Path) -> None:
    (tmp_path / "REC1.rttm").write_text(_SEGMENT_RTTM)
    hyp_dir, ref_dir = tmp_path / "hyp", tmp_path / "ref"
    hyp_dir.mkdir()
    ref_dir.mkdir()
    (ref_dir / "REC1.json").write_text(
        json.dumps(
            {
                "schema": "ot-parity-ref/v1",
                "recording_id": "REC1",
                "corpus": "ami",
                "words": _REF_WORDS,
                "turns_rttm": str(tmp_path / "REC1.rttm"),
                "scored_region": [0.0, 30.0],
            }
        )
    )
    (hyp_dir / "REC1.json").write_text(
        json.dumps(
            {
                "schema": "ot-parity-hyp/v1",
                "recording_id": "REC1",
                "system": "unit",
                "system_meta": {},
                "audio_sha256": None,
                "duration_s": 30.0,
                "words": [],
                "turns": _TURNS,
            }
        )
    )
    default, words = tmp_path / "d.json", tmp_path / "w.json"
    base = ["--hyp", str(hyp_dir), "--ref", str(ref_dir)]
    assert score_diar_parity.main([*base, "--out", str(default)]) == 0
    assert score_diar_parity.main([*base, "--ref-turns", "words", "--out", str(words)]) == 0
    assert "options" not in json.loads(default.read_text())
    assert json.loads(words.read_text())["options"] == {"ref_turns": "words"}


_SPELLING = {"colours": "colors"}


def _normaliser() -> Any:
    from transformers.models.whisper.english_normalizer import EnglishTextNormalizer

    return EnglishTextNormalizer(_SPELLING)


def test_whisper_normaliser_equates_spellings_the_repo_normaliser_scores_as_errors() -> None:
    """Reference "Mr. Smith has twenty one colours" against "mister smith has 21 colors".

    Repo normalisation keeps "mr", "twenty", "one", "colours" apart from the hypothesis tokens, so
    WER is positive; the Whisper normaliser maps both sides to "mister smith has 21 colors": 0.
    """
    ref = _ref(
        [
            _w(t, 0.5 * i, 0.5 * i + 0.4, "A")
            for i, t in enumerate(["Mr.", "Smith", "has", "twenty", "one", "colours"])
        ]
    )
    hyp = _hyp(
        [
            _w(t, 0.5 * i, 0.5 * i + 0.4, "S")
            for i, t in enumerate(["mister", "smith", "has", "21", "colors"])
        ]
    )
    plain = asr_metrics.summarize([asr_metrics.count_recording(ref, hyp)])
    normed = asr_metrics.summarize([asr_metrics.count_recording(ref, hyp, _normaliser())])
    assert "wer_whisper" not in plain
    assert plain["wer"]["value"] > 0
    assert normed["wer_whisper"]["value"] == 0.0
    assert normed["wer_whisper"]["n"] == 5
    assert normed["wer"] == plain["wer"]


def test_whisper_normaliser_cli_defaults_to_the_pinned_spelling_map(tmp_path: Path) -> None:
    ref_dir, hyp_dir = tmp_path / "ref", tmp_path / "hyp"
    ref_dir.mkdir()
    hyp_dir.mkdir()
    base = ["--hyp", str(hyp_dir), "--ref", str(ref_dir), "--out", str(tmp_path / "o.json")]
    (ref_dir / "REC1.json").write_text(
        json.dumps(
            {
                "schema": "ot-parity-ref/v1",
                "recording_id": "REC1",
                "corpus": "ami",
                "words": [_w("hello", 0.0, 1.0, "A")],
                "turns_rttm": "x.rttm",
                "scored_region": [0.0, 30.0],
            }
        )
    )
    (hyp_dir / "REC1.json").write_text(
        json.dumps(
            {
                "schema": "ot-parity-hyp/v1",
                "recording_id": "REC1",
                "system": "unit",
                "system_meta": {},
                "audio_sha256": None,
                "duration_s": 30.0,
                "words": [_w("hello", 0.0, 1.0, "S")],
                "turns": [],
            }
        )
    )
    assert score_asr_parity.main([*base, "--normalizer", "whisper"]) == 0
    pinned = json.loads((tmp_path / "o.json").read_text())["options"]
    assert pinned["whisper_spelling_sha256"] == _PINNED_SHA256
    spelling = tmp_path / "english.json"
    spelling.write_text(json.dumps(_SPELLING))
    assert (
        score_asr_parity.main(
            [*base, "--normalizer", "whisper", "--whisper-spelling", str(spelling)]
        )
        == 0
    )
    doc = json.loads((tmp_path / "o.json").read_text())
    assert doc["options"]["normalizer"] == "whisper"
    assert doc["options"]["whisper_spelling_sha256"] != _PINNED_SHA256
    assert doc["aggregate"]["wer_whisper"]["value"] == 0.0


def test_the_vendored_whisper_spelling_map_is_the_upstream_file_with_its_licence() -> None:
    import hashlib

    data = _SCRIPTS_DIR / "parity" / "data" / "whisper_normalizer"
    assert hashlib.sha256((data / "english.json").read_bytes()).hexdigest() == _PINNED_SHA256
    assert "MIT License" in (data / "LICENSE").read_text()
    provenance = (data / "PROVENANCE.txt").read_text()
    assert _PINNED_SHA256 in provenance and "ea1c266709125f68a89acdc0c6ddbde6773eb0ed" in provenance
    assert data / "english.json" == score_asr_parity.PINNED_SPELLING
    normalise = score_asr_parity.whisper_normalizer(score_asr_parity.PINNED_SPELLING)
    assert normalise("Mr. Smith had 20mm, colour") == "mister smith had 20 mm color"


def _timed(words: list[tuple[str, float, str]]) -> list[dict[str, Any]]:
    return [_w(text, t, t + 0.4, spk) for text, t, spk in words]


def test_tcpwer_counts_a_word_outside_the_collar_as_an_error_that_wer_does_not() -> None:
    ref = _ref(_timed([("hello", 0.0, "A"), ("world", 1.0, "A"), ("again", 2.0, "A")]))
    late = schema.parse_hypothesis(
        {
            "schema": "ot-parity-hyp/v1",
            "recording_id": "REC1",
            "system": "unit",
            "system_meta": {},
            "audio_sha256": None,
            "duration_s": 30.0,
            "words": _timed([("hello", 0.0, "1"), ("world", 1.0, "1"), ("again", 9.0, "1")]),
            "turns": [],
        }
    )
    counts = asr_metrics.count_recording(ref, late, None, 5.0)
    plain = asr_metrics.count_recording(ref, late)
    assert (counts.tcp_errors, counts.tcp_length) == (2, 3)
    assert plain.wer_errors == 0 and "tcpwer" not in asr_metrics.summarize([plain])
    agg = asr_metrics.summarize([counts])
    assert agg["tcpwer"]["value"] == pytest.approx(2 / 3, abs=1e-6) and agg["tcpwer"]["n"] == 3
    assert agg["cpwer"]["value"] == 0.0


def test_tcpwer_option_is_recorded_and_off_by_default(tmp_path: Path) -> None:
    ref_dir, hyp_dir = tmp_path / "ref", tmp_path / "hyp"
    ref_dir.mkdir()
    hyp_dir.mkdir()
    (ref_dir / "REC1.json").write_text(
        json.dumps(
            {
                "schema": "ot-parity-ref/v1",
                "recording_id": "REC1",
                "corpus": "ami",
                "words": [_w("hello", 0.0, 1.0, "A")],
                "turns_rttm": "x.rttm",
                "scored_region": [0.0, 30.0],
            }
        )
    )
    (hyp_dir / "REC1.json").write_text(
        json.dumps(
            {
                "schema": "ot-parity-hyp/v1",
                "recording_id": "REC1",
                "system": "unit",
                "system_meta": {},
                "audio_sha256": None,
                "duration_s": 30.0,
                "words": [_w("hello", 0.0, 1.0, "S")],
                "turns": [],
            }
        )
    )
    base = ["--hyp", str(hyp_dir), "--ref", str(ref_dir), "--out", str(tmp_path / "o.json")]
    assert score_asr_parity.main(base) == 0
    assert "tcpwer" not in json.loads((tmp_path / "o.json").read_text())["aggregate"]
    assert score_asr_parity.main([*base, "--tcpwer-collar", "5"]) == 0
    doc = json.loads((tmp_path / "o.json").read_text())
    assert doc["options"] == {"tcpwer_collar_s": 5.0} and doc["aggregate"]["tcpwer"]["value"] == 0.0
