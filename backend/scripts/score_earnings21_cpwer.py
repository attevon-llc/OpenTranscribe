"""Earnings-21 reference and token normalization for cpWER scoring (issue #193).

Earnings-21 (``github.com/revdotcom/speech-datasets``) is interview-style earnings calls. Its
``.nlp`` references carry token + speaker but the ``ts``/``endTs`` columns are *empty*, so per-word
timing metrics (WSER, DER) are unavailable and the right metric is **cpWER** (concatenated
minimum-permutation WER via ``meeteval``), which needs no word timing.

This module is the token normalizer of that score: :func:`normalize_token` lowercases and strips
punctuation so both sides are compared on attribution, not surface form. ``scripts/bench/parity`` loads
it by path (``parity._reuse``); the hypotheses come from ``ot-engine`` through the parity harness.

Refs: issue #193, docs/DIARIZATION_BOUNDARY_FIX_PLAN.md, docs/results/diarization-boundary/.
"""

from __future__ import annotations

import re
import unicodedata

# ──────────────────────────────────────────────────────────────────────────────
# Text normalization
# ──────────────────────────────────────────────────────────────────────────────

# Strip everything except letters, digits, and apostrophes (kept so "culp's" stays one
# token). cpWER is raw text WER under the optimal speaker permutation, so without this the
# rate is dominated by surface differences — Earnings-21 tokens carry mixed case and digits
# ("Good", "Culp's", "2020"), while WhisperX lowercases/renders differently — not by
# attribution errors. This light normalizer (lowercase, drop punctuation, collapse
# whitespace) brings the metric in line with how cpWER is reported in the literature.
_PUNCT_RE = re.compile(r"[^\w']", flags=re.UNICODE)
_DROP_RE = re.compile(r"[^a-z0-9']")


def normalize_token(token: str) -> str:
    """Lowercase + strip punctuation/diacritics from one token (may return "").

    Returns the empty string for punctuation-only tokens; callers drop those so they do
    not become spurious word-count mass in cpWER.
    """
    token = unicodedata.normalize("NFKD", token).lower()
    token = "".join(c for c in token if not unicodedata.combining(c))
    token = _PUNCT_RE.sub("", token)
    token = _DROP_RE.sub("", token)
    return token.strip("'")
