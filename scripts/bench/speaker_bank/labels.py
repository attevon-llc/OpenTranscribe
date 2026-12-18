"""Reference labels: one line per reference turn, with a global participant id, written once.

Derived from the reference RTTM (the same file the DER scorer reads) and independent of any
producer, so no later run can relabel a voice (plan A.4.2). ``participant_id`` is global and
namespaced for the corpora whose speaker codes are person ids (AMI ``ami:FEE005``, ICSI
``icsi:me011``, Karpathy ``karpathy:Andrej Karpathy``); Earnings-21 speakers are file-local, so
they get ``earnings21:<file>:<label>`` and ``participant_global: false``.

``overlap_s`` is how many seconds of the turn another speaker also speaks in; ``clean_spans`` are
the sub-spans of the turn nobody else speaks in, which is what the ``turn`` vectors are built from.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass
from typing import Any

from parity.schema import BANK_LABELS_SCHEMA

from speaker_bank.catalog import Recording
from speaker_bank.errors import BankError
from speaker_bank.store import sha256_bytes

_MS = 3  # RTTM resolution: all times are rounded to milliseconds

LOCAL_DATASETS = ('earnings21',)


@dataclass(frozen=True, slots=True)
class RefTurn:
    """One reference speaker turn."""

    start: float
    end: float
    speaker: str


def parse_rttm(text: str) -> list[RefTurn]:
    """Reference turns from RTTM text; the speaker label is everything from field 8 on.

    A label may contain spaces ("Andrej Karpathy"); ``parts[7]`` alone would merge two speakers
    that share a first name (the same rule as ``scripts/bench/rttm_io.py``).
    """
    turns = []
    for line in text.splitlines():
        parts = line.split()
        if not parts or parts[0] != 'SPEAKER':
            continue
        start, duration = float(parts[3]), float(parts[4])
        label = ' '.join(parts[7:]).replace('<NA>', '').strip() or parts[7]
        turns.append(RefTurn(round(start, _MS), round(start + duration, _MS), label))
    return sorted(turns, key=lambda t: (t.start, t.end, t.speaker))


def participant(dataset: str, recording_id: str, label: str) -> tuple[str, bool]:
    """``(participant_id, is_global)`` for a reference speaker label."""
    if dataset in LOCAL_DATASETS:
        return f'{dataset}:{recording_id}:{label}', False
    return f'{dataset}:{label}', True


def _merge(spans: list[tuple[float, float]]) -> list[tuple[float, float]]:
    merged: list[tuple[float, float]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _others(
    speaker_spans: dict[str, list[tuple[float, float]]], speaker: str
) -> list[tuple[float, float]]:
    return _merge([s for other, spans in speaker_spans.items() if other != speaker for s in spans])


def clean_spans(
    turn: RefTurn, others: list[tuple[float, float]], starts: list[float]
) -> list[tuple[float, float]]:
    """The parts of ``turn`` that no span in ``others`` (merged, sorted) covers."""
    first = max(bisect.bisect_right(starts, turn.start) - 1, 0)
    spans: list[tuple[float, float]] = []
    cursor = turn.start
    for start, end in others[first:]:
        if start >= turn.end:
            break
        if end <= cursor:
            continue
        if start > cursor:
            spans.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < turn.end:
        spans.append((cursor, turn.end))
    return [(round(a, _MS), round(b, _MS)) for a, b in spans if b > a]


def build_labels(recording: Recording, rttm_text: str) -> list[dict[str, Any]]:
    """The ``ot-speaker-bank-labels/v1`` lines of one recording, in turn order."""
    turns = parse_rttm(rttm_text)
    if not turns:
        raise BankError(f'{recording.recording_id}: the reference RTTM has no SPEAKER lines')
    rttm_sha = sha256_bytes(rttm_text.encode())
    by_speaker: dict[str, list[tuple[float, float]]] = {}
    for t in turns:
        by_speaker.setdefault(t.speaker, []).append((t.start, t.end))
    others = {s: _others(by_speaker, s) for s in by_speaker}
    other_starts = {s: [a for a, _ in spans] for s, spans in others.items()}
    rows = []
    for i, turn in enumerate(turns):
        spans = clean_spans(turn, others[turn.speaker], other_starts[turn.speaker])
        pid, is_global = participant(recording.dataset, recording.recording_id, turn.speaker)
        rows.append(
            {
                'schema': BANK_LABELS_SCHEMA,
                'dataset': recording.dataset,
                'split': recording.split,
                'recording_id': recording.recording_id,
                'recording_sha256': recording.audio_sha256,
                'turn_id': f'{recording.recording_id}:{i:06d}',
                'start_s': turn.start,
                'end_s': turn.end,
                'ref_speaker': turn.speaker,
                'participant_id': pid,
                'participant_global': is_global,
                'overlap_s': round(turn.end - turn.start - sum(b - a for a, b in spans), _MS),
                'clean_spans': [[a, b] for a, b in spans],
                'reference_rttm_sha256': rttm_sha,
                'acceptance_only': recording.acceptance_only,
            }
        )
    return rows
