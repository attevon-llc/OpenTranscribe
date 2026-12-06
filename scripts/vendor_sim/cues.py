"""Reference words collapsed into the cue-level transcript a vendor delivers (``ot-vendor-cues/v1``).

Teams (VTT voice tags), Google Meet (transcript entries) and Recall.ai meeting-caption transcripts
carry cues, not word times (plan section 5.2). A cue is one participant's run of words: it ends at a
pause longer than ``max_gap_s`` or when it would pass ``max_len_s``. Untimed reference words stay
in the text of the cue they sit in and add no time.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from parity.schema import VENDOR_CUES_SCHEMA
from speaker_bank.labels import participant

from vendor_sim.spans import rnd


def _stream_cues(
    words: Sequence[dict[str, Any]], max_gap_s: float, max_len_s: float
) -> list[dict[str, Any]]:
    cues: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    pending: list[str] = []  # untimed words before the first timed one
    for word in words:
        start, end = word.get('start'), word.get('end')
        if start is None or end is None:
            if current is None:
                pending.append(word['w'])
            else:
                current['text'].append(word['w'])
                current['n_words'] += 1
            continue
        if current is not None and (
            start - current['end'] > max_gap_s or end - current['start'] > max_len_s
        ):
            cues.append(current)
            current = None
        if current is None:
            current = {'start': start, 'end': end, 'text': [*pending], 'n_words': len(pending)}
            pending = []
        current['end'] = max(current['end'], end)
        current['text'].append(word['w'])
        current['n_words'] += 1
    if current is not None:
        cues.append(current)
    return cues


def words_to_cues(
    words: Sequence[dict[str, Any]],
    *,
    dataset: str,
    recording_id: str,
    max_gap_s: float = 1.0,
    max_len_s: float = 15.0,
) -> dict[str, Any]:
    """``ot-vendor-cues/v1`` of ``words`` (``w``, ``start``, ``end``, ``speaker``), cues in time order.

    ``words`` is in reading order; each speaker's words keep that order inside their own stream.
    """
    by_speaker: dict[str, list[dict[str, Any]]] = {}
    for word in words:
        by_speaker.setdefault(str(word.get('speaker')), []).append(word)
    cues: list[dict[str, Any]] = []
    for speaker, stream in sorted(by_speaker.items()):
        who, _ = participant(dataset, recording_id, speaker)
        for cue in _stream_cues(stream, max_gap_s, max_len_s):
            cues.append(
                {
                    'participant_id': who,
                    'start': rnd(cue['start']),
                    'end': rnd(cue['end']),
                    'text': ' '.join(cue['text']),
                    'n_words': cue['n_words'],
                }
            )
    cues.sort(key=lambda c: (c['start'], c['participant_id']))
    return {
        'schema': VENDOR_CUES_SCHEMA,
        'recording_id': recording_id,
        'dataset': dataset,
        'max_gap_s': max_gap_s,
        'max_len_s': max_len_s,
        'n_source_words': len(words),
        'cues': cues,
    }
