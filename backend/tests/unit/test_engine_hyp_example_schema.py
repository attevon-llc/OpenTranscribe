"""The engine's per-file ASR example writes hypotheses the parity scorer can load.

``engine/crates/ot-engine-asr/examples/asr_file.rs`` scores one model family against the
baseline by writing ``ot-parity-hyp/v1``. The committed sample is its real output (fake backend,
Silero VAD, ``backend/tests/fixtures/media/sample_short.wav``); if the example's JSON drifts from
the schema, ``scripts/bench/parity/schema.py`` stops loading it and this fails before a scoring run
does.
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRIPTS_DIR = _REPO_ROOT / "scripts" / "bench"
_SAMPLE = _REPO_ROOT / "engine/crates/ot-engine-asr/tests/fixtures/asr_file.sample_short.hyp.json"

if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from parity import schema


def _sample() -> dict[str, Any]:
    doc: dict[str, Any] = json.loads(_SAMPLE.read_text(encoding="utf-8"))
    return doc


def test_the_example_output_loads_as_a_hypothesis() -> None:
    hyp = schema.load_hypothesis(_SAMPLE)

    assert hyp.recording_id == "sample_short"
    assert hyp.system == "ot-engine-asr/fake"
    assert hyp.system_meta["asr_model"] == "fake"
    assert hyp.duration_s == 10.0
    assert hyp.turns == ()
    assert len(hyp.words) == 10
    assert all(0.0 <= w.start < w.end <= 10.0 for w in hyp.words)
    assert [w.start for w in hyp.words] == sorted(w.start for w in hyp.words)
    assert all(w.p is not None and 0.0 <= w.p <= 1.0 for w in hyp.words)


def test_a_word_without_a_start_is_refused() -> None:
    doc = copy.deepcopy(_sample())
    del doc["words"][3]["start"]

    with pytest.raises(schema.SchemaError, match=r"words\[3\]: missing required field 'start'"):
        schema.parse_hypothesis(doc)
