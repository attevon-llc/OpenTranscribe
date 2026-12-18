"""Unit tests for the Earnings-21 token normalizer used by the parity harness (issue #193)."""

from __future__ import annotations

import sys
from pathlib import Path

# Make ``scripts.score_earnings21_cpwer`` importable (backend/ is on sys.path via conftest,
# so ``scripts`` resolves to backend/scripts as a namespace package).
_BACKEND_DIR = Path(__file__).resolve().parent.parent.parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from scripts.score_earnings21_cpwer import normalize_token


def test_normalize_token_lowercases_and_strips():
    """Mixed case, punctuation, and diacritics collapse; punct-only tokens vanish."""
    assert normalize_token("Good") == "good"
    assert normalize_token("Culp's") == "culp's"
    assert normalize_token("call,") == "call"
    assert normalize_token("2020") == "2020"
    assert normalize_token("naïve") == "naive"
    assert normalize_token("--") == ""
