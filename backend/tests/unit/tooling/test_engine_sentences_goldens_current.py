"""The engine's sentence-splitting goldens still equal what NLTK produces.

``engine/crates/ot-engine-text/tests/sentences_goldens.rs`` holds ``Text.Sentences`` equal to the
file ``scripts/engine/fixtures/gen_sentence_goldens.py`` writes from NLTK itself
(``tests/fixtures/engine_sentences/sentences.json``). A change to the cases, the generator's
policy or the NLTK pin must regenerate that file, or the Rust test would hold the engine to a
stale oracle.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
GENERATOR = REPO / "scripts" / "engine" / "fixtures" / "gen_sentence_goldens.py"
TIMEOUT_S = 300


def _check(*extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(GENERATOR), "--check", *extra],
        capture_output=True,
        text=True,
        timeout=TIMEOUT_S,
        check=False,
        cwd=REPO,
    )


def test_committed_goldens_equal_the_nltk_oracle():
    pytest.importorskip(
        "nltk", reason="needs nltk: the generator reads NLTK and the backend no longer installs it"
    )
    result = _check()

    assert result.returncode == 0, f"stale goldens:\n{result.stderr}"


def test_check_fails_when_the_golden_is_missing(tmp_path):
    """The check can fail: against an empty directory the file is reported stale."""
    pytest.importorskip(
        "nltk", reason="needs nltk: the generator reads NLTK and the backend no longer installs it"
    )
    result = _check("--out", str(tmp_path / "sentences.json"))

    assert result.returncode == 1
    assert "out of date" in result.stderr
