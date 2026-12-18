"""Real speaker vectors from the pinned speaker bank, for index-parity tests.

The bank (``scripts/bench/speaker_bank``, key ``reference`` / kind ``speaker``) holds 256-d unit
voiceprints of the AMI and ICSI participants, pinned by a committed sha256 manifest. Every read
goes through ``speaker_bank.consume`` so a changed or missing file is refused, never read.
The bank lives in the main checkout's git-ignored ``benchmark/`` (or ``$OT_SPEAKER_BANK_ROOT``);
a missing bank raises, because a parity test that silently ran on nothing would verify nothing.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "bench"
#: ``reference`` producer, kind ``speaker`` (docs/results/benchmark-corpus/speaker_bank_keys.json).
REFERENCE_SPEAKER_KEY = "5d5e9edd98fa7e30"
EMBEDDING_DIMENSION = 256
_UNIT_TOLERANCE = 1e-3


@dataclass(frozen=True)
class BankSpeaker:
    """One voiceprint: a participant in one recording."""

    participant_id: str
    recording_id: str
    vector: np.ndarray


def load_reference_speakers(max_recordings: int | None = None) -> list[BankSpeaker]:
    """Verified reference speaker vectors, in recording order.

    Raises:
        speaker_bank.errors.BankError: A file differs from the manifest or the bank is absent.
        ValueError: No vectors were found, or a vector is not 256-d and unit length.
    """
    if str(_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(_SCRIPTS))
    from safetensors.numpy import load_file
    from speaker_bank import consume
    from speaker_bank import store

    layout = store.Layout(store.default_root())
    recordings = consume.recordings_of(layout, REFERENCE_SPEAKER_KEY, None)[:max_recordings]
    consume.verify_read_set(
        layout, store.DEFAULT_MANIFEST, store.DEFAULT_KEYS, REFERENCE_SPEAKER_KEY, recordings
    )
    speakers: list[BankSpeaker] = []
    for dataset, recording_id in recordings:
        vectors = load_file(
            str(layout.recording_file(REFERENCE_SPEAKER_KEY, dataset, recording_id, "safetensors"))
        )["vectors"]
        rows_path = layout.recording_file(
            REFERENCE_SPEAKER_KEY, dataset, recording_id, "rows.jsonl"
        )
        rows = [json.loads(line) for line in rows_path.read_text().splitlines()]
        for row in rows:
            vector = np.asarray(vectors[row["row"]], dtype=np.float64)
            speakers.append(BankSpeaker(row["participant_id"], recording_id, vector))
    return _validated(speakers)


def _validated(speakers: list[BankSpeaker]) -> list[BankSpeaker]:
    if not speakers:
        raise ValueError("the speaker bank returned no vectors: a parity run on nothing is void")
    for speaker in speakers:
        if speaker.vector.shape != (EMBEDDING_DIMENSION,):
            raise ValueError(f"{speaker.recording_id}: not {EMBEDDING_DIMENSION}-d")
        if abs(float(np.linalg.norm(speaker.vector)) - 1.0) > _UNIT_TOLERANCE:
            raise ValueError(f"{speaker.recording_id}: not unit length")
    return speakers
