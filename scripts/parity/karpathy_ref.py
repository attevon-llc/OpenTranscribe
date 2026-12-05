"""``ot-parity-ref/v1`` references for the Karpathy hand-labelled recording.

The labels are the maintainer's hand-corrected words (``reference.words.json``: ``word``, ``start``,
``end``, ``speaker``) and turns (``reference.rttm``) of the 66-minute recording and its first-ten-minute
cut. They are an acceptance fixture: a gate reads them, nothing is ever tuned on them. The 10-minute
cut shares the full recording's labels; the scorer crops both sides to the hypothesis audio, so the
same words serve both ids.

The directory is read, never copied or committed; only the references built from it are written.
"""

from __future__ import annotations

import wave
from pathlib import Path
from typing import Any

from parity.nxt_words import reference_doc

CORPUS = 'karpathy'
RECORDINGS = {'karpathy_full': 'audio.wav', 'karpathy_10m': 'karpathy_10m.wav'}


def wav_seconds(path: Path) -> float:
    """Duration of a PCM WAV from its header."""
    with wave.open(str(path), 'rb') as fh:
        return fh.getnframes() / fh.getframerate()


def read_words(words_json: Path) -> list[dict[str, Any]]:
    """The hand-labelled words, text stripped, empty words dropped."""
    import json

    raw = json.loads(words_json.read_text(encoding='utf-8'))
    words = [
        {
            'w': item['word'].strip(),
            'start': item['start'],
            'end': item['end'],
            'speaker': item['speaker'],
        }
        for item in raw
    ]
    return [w for w in words if w['w']]


def build_references(directory: Path) -> dict[str, dict[str, Any]]:
    """``{recording_id: ot-parity-ref/v1 document}`` for the full recording and the 10-minute cut."""
    words = read_words(directory / 'reference.words.json')
    return {
        recording: reference_doc(
            recording,
            CORPUS,
            [dict(w) for w in words],
            'reference.rttm',
            round(wav_seconds(directory / audio), 3),
        )
        for recording, audio in RECORDINGS.items()
    }
