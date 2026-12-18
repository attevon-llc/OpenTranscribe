"""Stored diarization outputs read back through the existing parity schema."""

from __future__ import annotations

import json
import sys
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from parity.schema import parse_hypothesis
from speaker_bank import catalog
from speaker_bank.producers import outputs

_RTTM = Path(__file__).resolve().parents[1] / "fixtures" / "speaker_bank" / "ES2004a.head.rttm"


def test_the_stored_hypothesis_is_readable_by_the_existing_scorer_schema():
    recording = catalog.Recording("ami", "ES2004a", "test", Path("x.wav"), "f" * 64, 1049.0, _RTTM)
    doc = outputs.hyp_document(
        recording, "v070-native", [(0.0, 1.5, "SPEAKER_00")], {"engine": "t"}
    )
    hyp = parse_hypothesis(json.loads(doc))
    assert hyp.turns[0].speaker == "SPEAKER_00" and hyp.system == "v070-native"


def test_rttm_text_round_trips_through_the_reference_parser():
    from speaker_bank import labels

    turns = [(0.0, 1.792, "SPEAKER_00"), (10.944, 14.737, "SPEAKER_01")]
    parsed = labels.parse_rttm(outputs.rttm_text("ES2004a", turns).decode())
    assert [(t.start, t.end, t.speaker) for t in parsed] == turns
