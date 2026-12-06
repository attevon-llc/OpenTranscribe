"""Which reference participant does a system speaker overlap most?

For the ``speaker`` vectors of a system producer: each system speaker carries the reference
participant whose turns cover most of its speech, the overlap in seconds and the purity (the
share of its reference-covered speech that the best participant owns).
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def map_speakers(
    hyp_turns: list[tuple[float, float, str]], labels: list[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """``{sys_speaker: {participant_id, ref_speaker, overlap_s, purity, speech_s}}``.

    ``labels`` are reference turn rows (``start_s``, ``end_s``, ``participant_id``,
    ``ref_speaker``); overlapped reference speech counts for every speaker in it.
    """
    ref = sorted(labels, key=lambda r: r['start_s'])
    per: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    speech: dict[str, float] = defaultdict(float)
    names: dict[str, str] = {}
    for start, end, speaker in hyp_turns:
        speech[speaker] += end - start
        for row in ref:
            if row['start_s'] >= end:
                break
            ov = _overlap(start, end, row['start_s'], row['end_s'])
            if ov > 0:
                per[speaker][row['participant_id']] += ov
                names[row['participant_id']] = row['ref_speaker']
    out: dict[str, dict[str, Any]] = {}
    for speaker, total in speech.items():
        scores = per.get(speaker, {})
        if not scores:
            out[speaker] = {
                'participant_id': None,
                'ref_speaker': None,
                'overlap_s': 0.0,
                'purity': 0.0,
                'speech_s': round(total, 3),
            }
            continue
        best = max(sorted(scores), key=lambda p: scores[p])
        out[speaker] = {
            'participant_id': best,
            'ref_speaker': names[best],
            'overlap_s': round(scores[best], 3),
            'purity': round(scores[best] / sum(scores.values()), 4),
            'speech_s': round(total, 3),
        }
    return out
