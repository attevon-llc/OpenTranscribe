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

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRIPTS_DIR = _REPO_ROOT / "scripts"
_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "parity"

if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from parity import ami_nxt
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
