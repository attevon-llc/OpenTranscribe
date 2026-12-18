"""Assign a vendor transcript to our speaker turns (row E-6): the app's merge, no forced aligner.

*Word-timed* transcripts go through the app's ``assign_speakers`` (word against turn overlap, the
nearest turn for a word in a gap): the same function the pipeline uses for its own words. *Cue-level*
transcripts (Teams, Meet, Recall captions) give each cue to the speaker with the largest overlap; a
cue whose best speaker holds under ``SHARE_MIN`` of it is split at our turn boundaries, its words
timed by character count along the cue (``timing: interpolated``), and every word then goes through
the same ``assign_speakers``. The reference words stand in for the vendor's, so the word error rate
is zero by construction and cpWER and WSER measure attribution alone.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from vendor_sim import appenv
from vendor_sim import spans as sp
from vendor_sim.spans import Span

SHARE_MIN = 0.7


@dataclass(frozen=True, slots=True)
class OurTurn:
    """A turn of our own diarization with its start, end and speaker."""

    start: float
    end: float
    speaker: str


def assign_words(words: Sequence[Mapping[str, Any]], turns: Sequence[OurTurn]) -> list[str]:
    """The speaker the app's ``assign_speakers`` gives each timed word (``word``, ``start``, ``end``)."""
    if not turns or not words:
        return []
    appenv.prepare()
    from app.services.diarization.speaker_assigner import assign_speakers, diarize_segments_to_frame

    body = [{'word': w['word'], 'start': w['start'], 'end': w['end']} for w in words]
    segment = {'start': body[0]['start'], 'end': body[-1]['end'], 'words': body}
    result = assign_speakers(
        diarize_segments_to_frame(
            [SimpleNamespace(start=t.start, end=t.end, speaker=t.speaker) for t in turns]
        ),
        {'segments': [segment]},
        'word',
    )
    return [str(w['speaker']) for w in result['segments'][0]['words']]


def _shares(cue: Mapping[str, Any], turns: Sequence[OurTurn]) -> dict[str, float]:
    by_label: dict[str, list[Span]] = {}
    for t in turns:
        by_label.setdefault(t.speaker, []).append((t.start, t.end))
    length = cue['end'] - cue['start']
    window = [(cue['start'], cue['end'])]
    covered = {
        label: sp.length(sp.subtract(window, sp.subtract(window, spans)))
        for label, spans in by_label.items()
    }
    return {label: s / length for label, s in covered.items() if length > 0 and s > 0}


def interpolate(cue: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The cue's words, timed by character count along the cue."""
    tokens = str(cue['text']).split()
    total = sum(len(t) for t in tokens) or 1
    span = cue['end'] - cue['start']
    done, out = 0, []
    for token in tokens:
        out.append(
            {
                'word': token,
                'start': cue['start'] + span * done / total,
                'end': cue['start'] + span * (done + len(token)) / total,
                'timing': 'interpolated',
            }
        )
        done += len(token)
    return out


def cue_words(cues: Sequence[Mapping[str, Any]], turns: Sequence[OurTurn]) -> list[dict[str, Any]]:
    """Every cue word with the speaker it is assigned (``speaker``), in time order."""
    words: list[dict[str, Any]] = []
    for cue in cues:
        pieces = interpolate(cue)
        if not pieces:
            continue
        shares = _shares(cue, turns)
        best = max(sorted(shares), key=shares.__getitem__) if shares else None
        if best is not None and shares[best] >= SHARE_MIN:
            speakers = [best] * len(pieces)
        else:
            speakers = assign_words(pieces, turns)
        for piece, speaker in zip(pieces, speakers, strict=True):
            words.append({**piece, 'speaker': speaker})
    return sorted(words, key=lambda w: w['start'])
