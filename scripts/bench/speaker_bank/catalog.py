"""The recordings the bank covers: ids, audio, sha256 and reference RTTM, from the existing inventories.

No new inventory: AMI and ICSI come from ``/mnt/nas/datasets/speech/MANIFEST.tsv`` (audio sha256,
duration, split, reference RTTM), the Karpathy fixture from ``docs/results/benchmark-corpus/parity_karpathy.json``
and its directory. Named sets (``small``, ``ami-test16``, ``all`` ...) are selector lists in
``docs/results/benchmark-corpus/speaker_bank_sets.json``.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from parity.build_word_refs import DATASETS, KARPATHY_DIR

from speaker_bank.errors import BankError
from speaker_bank.store import CORPUS_DIR

SETS_SCHEMA = 'ot-speaker-bank-sets/v1'
DEFAULT_SETS = CORPUS_DIR / 'speaker_bank_sets.json'
KARPATHY_MANIFEST = CORPUS_DIR / 'parity_karpathy.json'


@dataclass(frozen=True, slots=True)
class Recording:
    """One benchmark recording with its audio, duration and reference RTTM."""

    dataset: str
    recording_id: str
    split: str
    audio_path: Path
    audio_sha256: str
    duration_s: float
    reference_rttm: Path
    acceptance_only: bool = False

    @property
    def key(self) -> str:
        """Return the unique ``dataset:recording_id`` key."""
        return f'{self.dataset}:{self.recording_id}'


def _speech_rows(manifest: Path, datasets_root: Path) -> list[Recording]:
    with manifest.open(encoding='utf-8', newline='') as fh:
        rows = list(csv.DictReader(fh, delimiter='\t'))
    return [
        Recording(
            dataset=r['dataset'],
            recording_id=r['meeting_id'],
            split=r['split'],
            audio_path=datasets_root / r['audio_path'],
            audio_sha256=r['sha256'],
            duration_s=float(r['duration_s']) if r['duration_s'] not in ('NA', '') else 0.0,
            reference_rttm=datasets_root / r['reference_rttm'],
        )
        for r in rows
    ]


def _karpathy_rows(manifest: Path, directory: Path) -> list[Recording]:
    files = json.loads(manifest.read_text(encoding='utf-8'))['files']
    return [
        Recording(
            dataset=f['dataset'],
            recording_id=f['recording_id'],
            split=f['split'],
            audio_path=directory / f['filename'],
            audio_sha256=f['sha256'],
            duration_s=float(f['duration_s']),
            reference_rttm=directory / f['reference_rttm'],
            acceptance_only=True,  # a gate reads it; nothing is tuned on it
        )
        for f in files
    ]


def load_catalog(
    *,
    speech_manifest: Path = DATASETS / 'MANIFEST.tsv',
    datasets_root: Path = DATASETS,
    karpathy_manifest: Path = KARPATHY_MANIFEST,
    karpathy_dir: Path = KARPATHY_DIR,
) -> dict[str, Recording]:
    """Every known recording keyed by ``<dataset>:<recording_id>``."""
    recordings = _speech_rows(speech_manifest, datasets_root) + _karpathy_rows(
        karpathy_manifest, karpathy_dir
    )
    return {r.key: r for r in recordings}


def load_sets(path: Path = DEFAULT_SETS) -> dict[str, list[dict[str, Any]]]:
    """Load the named recording sets, checking the schema version."""
    doc = json.loads(path.read_text(encoding='utf-8'))
    if doc.get('schema') != SETS_SCHEMA:
        raise BankError(f'{path}: schema must be {SETS_SCHEMA!r}')
    sets: dict[str, list[dict[str, Any]]] = doc['sets']
    return sets


def resolve_set(
    name: str,
    sets: dict[str, list[dict[str, Any]]],
    catalog: dict[str, Recording],
    _seen: tuple[str, ...] = (),
) -> list[Recording]:
    """The recordings of a named set, in catalog order, without duplicates."""
    if name not in sets:
        raise BankError(f'unknown set {name!r}; known: {sorted(sets)}')
    if name in _seen:
        raise BankError(f'set {name!r} includes itself')
    chosen: dict[str, Recording] = {}
    for selector in sets[name]:
        if 'set' in selector:
            for rec in resolve_set(selector['set'], sets, catalog, (*_seen, name)):
                chosen[rec.key] = rec
            continue
        dataset = selector['dataset']
        ids = selector.get('ids')
        for key, rec in catalog.items():
            if rec.dataset != dataset:
                continue
            if ids is not None and rec.recording_id not in ids:
                continue
            if 'split' in selector and rec.split != selector['split']:
                continue
            chosen[key] = rec
        for rid in ids or ():
            if f'{dataset}:{rid}' not in catalog:
                raise BankError(f'set {name!r}: {dataset}:{rid} is not in the catalog')
    return [chosen[k] for k in catalog if k in chosen]
