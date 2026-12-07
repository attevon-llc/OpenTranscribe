"""The eval harness's sentence split against the REAL engine (``Text.Sentences``).

``tests/eval/test_summary_detectors.py`` runs on a fake engine whose splitter cuts at every
full stop; whether the real Punkt model keeps an abbreviation inside its sentence is the
engine's behaviour, so it is asked here.

Needs a stack started with the engine; FAILS without one (no engine outside it, so an absent
engine is a broken stack, not a skip).

    cd backend && pytest -m integration tests/eval/test_summary_split_engine_live.py -v
"""

from __future__ import annotations

import pytest

from app.engine_client.client import engine_registered
from tests.eval.harness.summary_detectors import split_sentences

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _engine_is_deployed() -> None:
    assert engine_registered(), (
        "no engine is registered in this environment (OT_ENGINE_INTERNAL_SECRET_FILE); "
        "start the stack with the engine"
    )


def test_split_sentences_does_not_cut_at_abbreviations() -> None:
    """Fragments like "(TV-only vs." were being judged as truncation claims (plan 5.4, (b))."""
    text = (
        "Define the final scope of the remote control (TV-only vs. VCR functions) based on "
        "technical feasibility. They categorized hidden variables (e.g., scroll wheels), so the "
        "group solidified its direction. Materials (like latex) and options (push buttons vs. "
        "transcript) came before the July deadline."
    )
    out = split_sentences(text)
    assert len(out) == 3
    assert out[0].endswith("technical feasibility.")
    assert out[1].startswith("They categorized") and out[1].endswith("direction.")
    assert not any(s.endswith(("vs.", "e.g.,")) for s in out)
