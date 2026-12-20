"""The engine's lexical goldens and stopword data still equal what NLTK produces.

``engine/crates/ot-engine-text/tests/lexical_goldens.rs`` holds ``Text.Stem``, ``Stopwords`` and
``WordTokens`` equal to the file ``scripts/engine/fixtures/gen_lexical_goldens.py`` writes from
NLTK itself (``tests/fixtures/engine_lexical/lexical.json``); the same script writes the
stopword files the engine embeds. A change to the cases, the generator or the NLTK pin must
regenerate both, or the Rust test would hold the engine to a stale oracle.

The generator reads NLTK, so the check skips where NLTK is absent (the backend no longer
installs it); the host that regenerates has it in its generator environment.
"""

from __future__ import annotations

import pytest

from tests.unit.tooling import _nltk_golden_oracle as oracle

pytestmark = pytest.mark.unit

GENERATOR = "gen_lexical_goldens.py"


def test_committed_goldens_equal_the_nltk_oracle():
    oracle.require_nltk()
    result = oracle.check(GENERATOR)

    assert result.returncode == 0, f"stale goldens:\n{result.stderr}"


def test_check_fails_when_the_golden_is_missing(tmp_path):
    """The check can fail: against an empty directory the file is reported stale."""
    oracle.require_nltk()
    result = oracle.check(GENERATOR, "--out", str(tmp_path / "lexical.json"))

    assert result.returncode == 1
    assert "out of date" in result.stderr
