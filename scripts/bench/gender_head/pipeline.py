"""Loading the labelled corpus for train, evaluate and export: one place, one set of checks."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, cast

import numpy as np
from speaker_bank import catalog, store
from speaker_bank.catalog import Recording
from speaker_bank.errors import BankError

from gender_head import data, model, splits
from gender_head.train import Labelled, label_rows

DATASETS = ('ami', 'icsi')


class PendingLegError(RuntimeError):
    """Vectors the study needs are not in the bank yet; the coordinator runs the named leg."""


@dataclass(slots=True)
class Corpus:
    """Reference turn and speaker vectors of AMI and ICSI, labelled and sided."""

    turns: Labelled
    speakers: Labelled
    split: splits.Split
    fingerprint: model.Fingerprint
    key_ids: dict[str, str]
    attribute_sha256: dict[str, str]

    def side(self, labelled: Labelled, *sides: str) -> Labelled:
        """Return ``labelled`` restricted to the given split sides."""
        return labelled.on_side(*sides)


def leg_command(dataset: str) -> str:
    """Return the shell command that produces the bank leg for ``dataset``."""
    return f'scripts/bench/speaker_bank/run-bank.sh --gpu 1 --set {dataset} --producers reference'


def _recordings(dataset: str) -> list[Recording]:
    return cast(
        list[Recording], catalog.resolve_set(dataset, catalog.load_sets(), catalog.load_catalog())
    )


def _concat(parts: list[Labelled]) -> Labelled:
    return Labelled(
        np.vstack([p.x for p in parts]),
        [x for p in parts for x in p.participant],
        np.concatenate([p.sex for p in parts]),
        [x for p in parts for x in p.side],
        np.concatenate([p.speech_s for p in parts]),
        [r for p in parts for r in p.rows],
    )


def load_corpus(
    bank: data.BankPaths,
    turn_key: str = data.REFERENCE_TURN_KEY,
    speaker_key: str = data.REFERENCE_SPEAKER_KEY,
) -> Corpus:
    """Verify the bank, then read the reference vectors of both datasets.

    Raises ``PendingLegError`` naming the ``run-bank.sh`` command when a recording has no vectors:
    the study never computes an embedding.
    """
    data.verify_bank(bank, [turn_key, speaker_key])
    docs = {
        'turn': data.key_document(bank, turn_key, 'reference', 'turn'),
        'speaker': data.key_document(bank, speaker_key, 'reference', 'speaker'),
    }
    fingerprint = data.fingerprint_of(docs['turn'])
    if data.fingerprint_of(docs['speaker']) != fingerprint:
        raise BankError('the turn and speaker keys use different embedding models')
    sex_of: dict[str, str] = {}
    attr_sha: dict[str, str] = {}
    for dataset in DATASETS:
        path = bank.layout.attributes(dataset)
        rows = [json.loads(line) for line in data.read_pinned(bank, path).decode().splitlines()]
        sex_of.update({r['participant_id']: r['sex'] for r in rows if r['sex'] is not None})
        attr_sha[dataset] = store.sha256_file(path)
    loaded: dict[tuple[str, str], data.Vectors] = {}
    for dataset in DATASETS:
        recs = _recordings(dataset)
        for kind, key in (('turn', turn_key), ('speaker', speaker_key)):
            vectors = data.load_vectors(bank, key, recs, docs[kind])
            if vectors.missing:
                raise PendingLegError(
                    f'{len(vectors.missing)} of {len(recs)} {dataset} recordings have no {kind} '
                    f'vectors in key {key}; the coordinator runs: {leg_command(dataset)}'
                )
            loaded[(dataset, kind)] = vectors
    ami_turns = loaded[('ami', 'turn')]
    split = splits.build_split(
        {(r['participant_id'], r['split']) for r in ami_turns.rows if r['participant_id'] in sex_of}
    )

    def labelled(kind: str) -> Labelled:
        ami = loaded[('ami', kind)]
        icsi = loaded[('icsi', kind)]
        return _concat(
            [
                label_rows(ami.x, ami.rows, sex_of, split),
                label_rows(icsi.x, icsi.rows, sex_of, None),
            ]
        )

    return Corpus(
        labelled('turn'),
        labelled('speaker'),
        split,
        fingerprint,
        {'turn': turn_key, 'speaker': speaker_key},
        attr_sha,
    )


def split_summary(corpus: Corpus) -> dict[str, Any]:
    """Counts per side (participants by sex, vectors) for the run record."""
    out: dict[str, Any] = {
        'multi_split_participants': list(corpus.split.multi_split),
        'dropped_pairs': corpus.split.dropped_pairs,
        'unassigned_participants': list(corpus.split.unassigned),
    }
    for side in ('train', 'dev', 'test', 'cross'):
        sub = corpus.turns.on_side(side)
        people: dict[str, str] = dict(zip(sub.participant, sub.sex.tolist(), strict=True))
        out[side] = {
            'participants_M': sum(v == 'M' for v in people.values()),
            'participants_F': sum(v == 'F' for v in people.values()),
            'turn_vectors': len(sub),
            'speaker_pairs': len(corpus.speakers.on_side(side)),
        }
    return out
