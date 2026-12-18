"""Stored diarization outputs of a system producer, in the formats the existing scorer reads.

``rttm`` (exclusive, what the app consumed) and ``full.rttm`` (overlapping) are plain RTTM;
``hyp.json`` is ``ot-parity-hyp/v1`` with turns only, so ``scripts/bench/score_diar_parity.py`` reads
the bank directly.
"""

from __future__ import annotations

import json
from typing import Any

from parity.schema import HYP_SCHEMA

from speaker_bank.catalog import Recording

Turn = tuple[float, float, str]


def rttm_text(recording_id: str, turns: list[Turn]) -> bytes:
    """Render turns as RTTM text, ordered by start time."""
    lines = [
        f'SPEAKER {recording_id} 1 {start:.3f} {end - start:.3f} <NA> <NA> {speaker} <NA> <NA>\n'
        for start, end, speaker in sorted(turns)
    ]
    return ''.join(lines).encode()


def hyp_document(
    recording: Recording, system: str, turns: list[Turn], meta: dict[str, Any]
) -> bytes:
    """Render a hypothesis document (turns only, no words) as canonical bytes."""
    doc = {
        'schema': HYP_SCHEMA,
        'recording_id': recording.recording_id,
        'system': system,
        'audio_sha256': recording.audio_sha256,
        'duration_s': recording.duration_s,
        'words': [],
        'turns': [{'start': a, 'end': b, 'speaker': s} for a, b, s in sorted(turns)],
        'system_meta': meta,
    }
    return (json.dumps(doc, sort_keys=True, indent=2) + '\n').encode()
