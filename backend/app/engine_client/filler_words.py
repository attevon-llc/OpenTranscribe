"""Hesitation sounds in a Parakeet result: dropped unless the deployment asks for verbatim.

Parakeet (TDT) transcribes what is said, so "um" and "uh" come back as words. The industry default
is a clean transcript with an opt-in verbatim mode (Deepgram ``filler_words``, AssemblyAI
``disfluencies``, AWS Transcribe's vocabulary filter). Only sounds that are never a content word
are listed: ``oh``, ``ah``, ``er`` (emergency room) and ``err`` (to err) are real words and stay.
Whisper does not emit them and CrisperWhisper's bracket tokens have their own normalizer, so only a
Parakeet result is filtered.
"""

from __future__ import annotations

import re
from typing import Any
from typing import Final

#: Lower-case hesitation and back-channel sounds, as the dictionaries spell them.
FILLER_WORDS: Final = frozenset(
    {
        "uh",
        "uhh",
        "um",
        "umm",
        "uhm",
        "erm",
        "hmm",
        "hmmm",
        "mm",
        "mmm",
        "mhm",
        "mhmm",
        "uh-huh",
        "mm-hmm",
        "uh-uh",
        "mm-mm",
        "nuh-uh",
    }
)

_EDGE_PUNCTUATION: Final = ".,;:!?…\"'()"
_FILLER_IN_TEXT: Final = re.compile(
    r"(?<![\w'-])(?:" + "|".join(sorted(map(re.escape, FILLER_WORDS), key=len, reverse=True)) + r")"
    r"(?![\w'-])[,]?",
    re.IGNORECASE,
)


def is_filler(word: str) -> bool:
    """Whether one word token is a hesitation sound (case and edge punctuation ignored)."""
    return word.strip().strip(_EDGE_PUNCTUATION).lower() in FILLER_WORDS


def _clean_text(text: str) -> str:
    text = _FILLER_IN_TEXT.sub("", text)
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    text = re.sub(r",\s*([.!?])", r"\1", text)
    return re.sub(r"\s{2,}", " ", text).strip()


def drop_fillers(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Segments without their filler words; a segment that held only fillers is dropped."""
    out: list[dict[str, Any]] = []
    for seg in segments:
        words = [w for w in seg["words"] if not is_filler(w["word"])]
        text = _clean_text(seg["text"])
        if text and (words or not seg["words"]):
            out.append({**seg, "text": text, "words": words})
    return out
