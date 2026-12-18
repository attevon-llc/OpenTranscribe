"""Read a ``vendor-sim`` key of the speaker bank: voiceprint and probe vectors per participant.

The key is a ``speaker`` kind written by the ``rust-embed`` producer from a ``vendor-sim:<recipe>``
segmentation: one row per ``Embed`` item, ``item_kind`` ``voiceprint`` or ``probe``, with the
participant's id and its voice count (``n_members``, the truth the multi-voice check is scored
against). The reference ``turn`` key is read the same way for the rows that re-pool it (E-9) and for
the E-4 proxy. Nothing here writes to the bank.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from speaker_bank import store
from speaker_bank.catalog import Recording
from speaker_bank.errors import BankError
from speaker_bank.paths import UNIT_TOLERANCE, MissingKeyDataError
from speaker_bank.store import Layout, parse_jsonl, read_tensors


@dataclass(frozen=True, slots=True)
class VendorVector:
    """One vendor voiceprint or probe vector of a participant in a recording."""

    recording: str
    participant: str
    kind: str  # 'voiceprint' | 'probe'
    vector: np.ndarray
    quality: float
    speech_s: float
    n_members: int


def load_vendor_key(
    layout: Layout, key_id: str, recordings: Iterable[Recording]
) -> list[VendorVector]:
    """Every item vector of the key for ``recordings``; a missing file is a pending leg."""
    out: list[VendorVector] = []
    for rec in recordings:
        base = layout.recording_file(key_id, rec.dataset, rec.recording_id, 'safetensors')
        if not base.is_file():
            raise MissingKeyDataError(
                f'{key_id}/{rec.key}: no file (leg SX-L4 has not run: {base})'
            )
        tensors, _ = read_tensors(base)
        vectors = np.asarray(tensors['vectors'], dtype=np.float64)
        if vectors.size and not np.all(
            np.abs(np.linalg.norm(vectors, axis=1) - 1.0) <= UNIT_TOLERANCE
        ):
            raise BankError(f'{key_id}/{rec.key}: a vendor-sim vector is not unit length')
        quality = np.asarray(tensors['quality'], dtype=np.float64)
        rows = parse_jsonl(
            layout.recording_file(key_id, rec.dataset, rec.recording_id, 'rows.jsonl').read_bytes()
        )
        for row in rows:
            if row.get('item_kind') not in ('voiceprint', 'probe'):
                raise BankError(f'{key_id}/{rec.key}: row {row["row"]} is not a vendor-sim item')
            out.append(
                VendorVector(
                    rec.recording_id, row['participant_id'], row['item_kind'], vectors[row['row']],
                    float(quality[row['row']]), float(row.get('speech_s') or 0.0),
                    int(row['n_members']),
                )
            )  # fmt: skip # hand-wrapped call kept readable
    return out


@dataclass(frozen=True, slots=True)
class TurnVector:
    """The embedding of one speaker turn with its start time and speech duration."""

    start_s: float
    speech_s: float
    vector: np.ndarray


def load_turn_spans(
    layout: Layout, key_id: str, recordings: Iterable[Recording]
) -> dict[tuple[str, str], list[TurnVector]]:
    """``{(recording key, participant): turn vectors with their start and clean speech}``."""
    out: dict[tuple[str, str], list[TurnVector]] = {}
    for rec in recordings:
        base = layout.recording_file(key_id, rec.dataset, rec.recording_id, 'safetensors')
        if not base.is_file():
            raise MissingKeyDataError(f'{key_id}/{rec.key}: no file ({base})')
        tensors, _ = read_tensors(base)
        vectors = np.asarray(tensors['vectors'], dtype=np.float64)
        rows = parse_jsonl(
            layout.recording_file(key_id, rec.dataset, rec.recording_id, 'rows.jsonl').read_bytes()
        )
        for row in rows:
            speech = float(row.get('speech_s') or 0.0)
            if speech > 0 and row.get('participant_id'):
                turn = TurnVector(float(row['start_s']), speech, vectors[row['row']])
                out.setdefault((rec.key, row['participant_id']), []).append(turn)
    return out


def verify_bank(
    layout: Layout, manifest: Path, keys: Path, key_ids: Iterable[str], datasets: Iterable[str]
) -> None:
    """``bank.py verify`` for the keys and labels a command reads; any difference is a refusal."""
    prefixes = tuple(f'sets/{k}/' for k in key_ids) + tuple(f'labels/{d}/' for d in datasets)
    problems = store.verify(layout, manifest, keys, prefixes=prefixes)
    if problems:
        raise BankError('the bank differs from its manifest: ' + '; '.join(problems))


def load_turns(
    layout: Layout, key_id: str, recordings: Iterable[Recording]
) -> dict[tuple[str, str], tuple[np.ndarray, list[float]]]:
    """``{(recording key, participant): (turn vectors, clean speech seconds)}`` of a ``turn`` key."""
    return {
        key: (np.stack([t.vector for t in turns]), [t.speech_s for t in turns])
        for key, turns in load_turn_spans(layout, key_id, recordings).items()
    }
