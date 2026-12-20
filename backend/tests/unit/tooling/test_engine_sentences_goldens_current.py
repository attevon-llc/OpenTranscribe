"""The engine's sentence-splitting goldens still equal what NLTK produces.

``engine/crates/ot-engine-text/tests/sentences_goldens.rs`` holds ``Text.Sentences`` equal to the
file ``scripts/engine/fixtures/gen_sentence_goldens.py`` writes from NLTK itself
(``tests/fixtures/engine_sentences/sentences.json``). A change to the cases, the generator's
policy or the NLTK pin must regenerate that file, or the Rust test would hold the engine to a
stale oracle.
"""

from __future__ import annotations

import pytest

from tests.unit.tooling import _nltk_golden_oracle as oracle

pytestmark = pytest.mark.unit

GENERATOR = "gen_sentence_goldens.py"


def test_committed_goldens_equal_the_nltk_oracle():
    oracle.require_nltk()
    result = oracle.check(GENERATOR)

    assert result.returncode == 0, f"stale goldens:\n{result.stderr}"


def test_check_fails_when_the_golden_is_missing(tmp_path):
    """The check can fail: against an empty directory the file is reported stale."""
    oracle.require_nltk()
    result = oracle.check(GENERATOR, "--out", str(tmp_path / "sentences.json"))

    assert result.returncode == 1
    assert "out of date" in result.stderr
