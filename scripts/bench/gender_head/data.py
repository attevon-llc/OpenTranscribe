"""Reads of the speaker bank for the head: verified first, then only pinned files.

The study never computes an embedding. Every vector, row and label file is read through
``read_pinned`` (listed in the committed manifest and equal to its sha256), after ``verify_bank``
ran ``store.verify`` over the key sets and labels it uses, which is ``bank.py verify`` restricted to
them. A missing recording file is reported, never recomputed (a pending leg).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from safetensors.numpy import load as st_load
from speaker_bank import store
from speaker_bank.catalog import Recording
from speaker_bank.errors import BankError

from gender_head.model import Fingerprint

# The reference producer's keys of policy version 1 (docs/results/benchmark-corpus/speaker_bank_keys.json).
REFERENCE_TURN_KEY = 'd9afb5fdf1d8df9b'
REFERENCE_SPEAKER_KEY = '5d5e9edd98fa7e30'


@dataclass(frozen=True, slots=True)
class BankPaths:
    """Where the bank's layout, manifest and key files live."""

    layout: store.Layout
    manifest: Path = store.DEFAULT_MANIFEST
    keys: Path = store.DEFAULT_KEYS


@dataclass(slots=True)
class Vectors:
    """Float64 ``[n, 256]`` vectors with one row dict each, plus the recordings that had no file."""

    x: np.ndarray
    rows: list[dict[str, Any]]
    missing: list[str] = field(default_factory=list)


def verify_bank(bank: BankPaths, key_ids: Sequence[str]) -> None:
    """``bank.py verify`` for the given key sets and the labels; any problem is an error."""
    prefixes = tuple(f'sets/{k}/' for k in key_ids) + ('labels/',)
    problems = store.verify(bank.layout, bank.manifest, bank.keys, prefixes=prefixes)
    if problems:
        raise BankError('the bank differs from its manifest:\n  ' + '\n  '.join(problems))


def read_pinned(bank: BankPaths, path: Path) -> bytes:
    """The bytes of a bank file that is pinned in the manifest and equal to its pin."""
    pinned = store.read_manifest(bank.manifest).get(bank.layout.relative(path))
    if pinned is None:
        raise BankError(f'refusing to read {path}: it is not pinned in {bank.manifest.name}')
    data = path.read_bytes()
    if store.sha256_bytes(data) != pinned:
        raise BankError(f'MISMATCH {bank.layout.relative(path)}: a pinned file changed')
    return data


def key_document(bank: BankPaths, key_id: str, producer: str, kind: str) -> dict[str, Any]:
    """The key's ``KEY.json``; its producer and kind must be the ones the caller expects."""
    doc: dict[str, Any] = json.loads(read_pinned(bank, bank.layout.key_json(key_id)))
    ident = doc['identity']
    if (ident['producer'], ident['kind']) != (producer, kind):
        raise BankError(
            f'key {key_id} is {ident["producer"]}/{ident["kind"]}, expected {producer}/{kind}'
        )
    return doc


def fingerprint_of(key_doc: dict[str, Any]) -> Fingerprint:
    """The embedding space a key's vectors are in, from its identity (name and revision)."""
    model = key_doc['identity']['embedding_model']
    return Fingerprint(model['name'], model['revision'])


def load_vectors(
    bank: BankPaths, key_id: str, recordings: Sequence[Recording], key_doc: dict[str, Any]
) -> Vectors:
    """Every vector of ``key_id`` for ``recordings`` (those with files), pinned and validated."""
    xs: list[np.ndarray] = []
    rows: list[dict[str, Any]] = []
    missing: list[str] = []
    for rec in recordings:
        vec_path = bank.layout.recording_file(key_id, rec.dataset, rec.recording_id, 'safetensors')
        rows_path = bank.layout.recording_file(key_id, rec.dataset, rec.recording_id, 'rows.jsonl')
        if not vec_path.is_file():
            missing.append(rec.key)
            continue
        tensors = st_load(read_pinned(bank, vec_path))
        recording_rows = store.parse_jsonl(read_pinned(bank, rows_path))
        store.validate_rows(recording_rows, tensors, key_doc)
        for row in recording_rows:
            xs.append(tensors['vectors'][row['row']].astype(np.float64))
            rows.append(row)
    x = np.vstack(xs) if xs else np.zeros((0, 256), dtype=np.float64)
    return Vectors(x, rows, missing)
