#!/usr/bin/env python3
"""Cluster the bank's speaker or turn vectors by the app's own rules (plan rows X-1a, X-2, X-4).

Reads every recording of one ``speaker`` or ``turn`` key set and writes an
``ot-parity-cluster-hyp/v1`` clustering that ``scripts/score_cluster_parity.py`` scores against the
participant labels in the same key's ``rows.jsonl``:

    backend/venv/bin/python scripts/speaker_bank/recluster.py --key 7af9b7dc8fba0d96 \\
        --rule complete --out clusters_v070.json                  # v0.7.0 batch rule, float32 (X-1a)
    ... --rule complete --precision fp16 --report fp16.json       # what the GPU branch changed (X-2)
    ... --rule nearest-centroid --report online.json              # upload-time rule, in recording order (X-4)

With ``--precision fp16`` the report also gives the pairs that fall on the other side of the
threshold against float32, and how many items change cluster. Rules and the float16 assumption:
``speaker_bank/app_clustering.py``. Exit 0 on success, 1 on a refusal, 2 on misuse.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

import numpy as np

if __package__ in (None, ''):  # run as a script: put ``scripts/`` on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from parity import cluster_io

from speaker_bank import app_clustering, store
from speaker_bank.agreement import differing_slots
from speaker_bank.errors import BankError

THRESHOLD = 0.75  # backend/app/services/clustering/thresholds.py CLUSTER_ASSIGNMENT_THRESHOLD
VECTOR_KINDS = ('speaker', 'turn')


def load_vectors(
    layout: store.Layout, key_id: str, wanted: set[str] | None
) -> tuple[np.ndarray, list[tuple[str, int]]]:
    """All vectors of a key set, with their ``(recording_id, row)`` in recording order."""
    key_json = layout.key_json(key_id)
    if not key_json.is_file():
        raise BankError(f'{key_json} does not exist: no key set {key_id}')
    kind = json.loads(key_json.read_text(encoding='utf-8'))['identity']['kind']
    if kind not in VECTOR_KINDS:
        raise BankError(f'key {key_id} is kind {kind!r}; recluster needs one of {VECTOR_KINDS}')
    files = sorted(layout.key_dir(key_id).glob('*/*.safetensors'), key=lambda p: p.name)
    files = [f for f in files if wanted is None or f.stem in wanted]
    if not files:
        raise BankError(f'key {key_id} has no recordings {sorted(wanted or [])}')
    blocks, ids = [], []
    for path in files:
        tensors, _ = store.read_tensors(path)
        blocks.append(tensors['vectors'])
        ids += [(path.stem, i) for i in range(tensors['vectors'].shape[0])]
    return np.concatenate(blocks), ids


def cluster(vectors: np.ndarray, rule: str, precision: str, threshold: float) -> np.ndarray:
    if rule == 'nearest-centroid':
        if precision != 'fp32':
            raise BankError('the nearest-centroid rule has one precision (fp32)')
        return app_clustering.nearest_centroid_groups(vectors, threshold)
    sim = app_clustering.similarity_matrix(vectors, cast(app_clustering.Precision, precision))
    return app_clustering.complete_linkage_groups(sim, threshold)


def fp16_report(vectors: np.ndarray, threshold: float, labels: np.ndarray) -> dict[str, Any]:
    wide = app_clustering.similarity_matrix(vectors, 'fp32')
    narrow = app_clustering.similarity_matrix(vectors, 'fp16')
    reference = app_clustering.complete_linkage_groups(wide, threshold)
    return {
        'flipped_pairs': app_clustering.flipped_pairs(wide, narrow, threshold),
        'max_abs_similarity_error': float(np.abs(wide - narrow).max()),
        'items_changing_cluster': differing_slots(reference, labels),
        'clusters_fp32': int(reference.max() + 1),
    }


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or '').split('\n')[0])
    ap.add_argument('--key', required=True, help='key_id of a speaker or turn key set')
    ap.add_argument('--rule', choices=('complete', 'nearest-centroid'), default='complete')
    ap.add_argument('--precision', choices=('fp32', 'fp16'), default='fp32')
    ap.add_argument('--threshold', type=float, default=THRESHOLD, help='raw cosine (default 0.75)')
    ap.add_argument('--recordings', help='comma-separated recording ids (default: every one)')
    ap.add_argument('--out', type=Path, help='ot-parity-cluster-hyp/v1 file to write')
    ap.add_argument('--report', type=Path, help='JSON with cluster counts (and the fp16 effect)')
    ap.add_argument('--root', type=Path, help='bank root (default: the main checkout)')
    ap.add_argument('--manifest', type=Path, default=store.DEFAULT_MANIFEST)
    ap.add_argument('--keys', type=Path, default=store.DEFAULT_KEYS)
    args = ap.parse_args(argv)
    if not (args.out or args.report):
        ap.error('give --out and/or --report')
    try:
        layout = store.Layout(args.root or store.default_root())
        problems = store.verify(layout, args.manifest, args.keys, prefixes=(f'sets/{args.key}/',))
        if problems:
            raise BankError(
                'the key set differs from the committed manifest: ' + '; '.join(problems)
            )
        wanted = set(args.recordings.split(',')) if args.recordings else None
        vectors, ids = load_vectors(layout, args.key, wanted)
        labels = cluster(vectors, args.rule, args.precision, args.threshold)
        report: dict[str, Any] = {
            'rule': args.rule,
            'precision': args.precision,
            'threshold': args.threshold,
            'vectors': len(ids),
            'clusters': int(labels.max() + 1),
        }
        if args.precision == 'fp16':
            report['fp16_effect'] = fp16_report(vectors, args.threshold, labels)
    except BankError as exc:
        print(f'recluster: {exc}', file=sys.stderr)
        return 1
    if args.out:
        system = f'app-{args.rule}-{args.precision}'
        doc = cluster_io.hypothesis_document(
            system,
            args.key,
            ((rid, row, c) for (rid, row), c in zip(ids, labels, strict=True)),
            report,
        )
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_bytes(store.dump_json(doc))
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_bytes(store.dump_json(report))
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
