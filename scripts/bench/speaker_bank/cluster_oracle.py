#!/usr/bin/env python3
r"""scipy's answer for the Rust cross-file clustering (``engine/crates/ot-cluster``).

The oracle is the app's batch rule (``speaker_bank.app_clustering``: float32 unit rows, ``1 - cos``
clipped to [0, 2], scipy complete linkage, ``fcluster(t = 1 - threshold, "distance")``). Two files:

``golden``  the condensed float32 distance matrix of one key set's rows (distances only: no voice
            vector enters git), scipy's merge heights and its flat labels at each threshold.
            Read by ``ot-cluster``'s ``tests/golden.rs``.
``oracle``  for a key set: labels (numbered by first appearance, which is the id order the Rust
            side sorts into), each cluster's largest pairwise distance, and every merge height at
            or under the cut. The vectors stay in the bank; the ignored ``tests/bank_parity.rs``
            reads them by path (leg C-2) and fails when they are absent.

    scripts/bench/run-in-v070.sh scripts/bench/speaker_bank/cluster_oracle.py golden --key 5d5e9edd98fa7e30 \\
        --recordings ES2004a,ES2004b --thresholds 0.5,0.75 --out golden.json
    scripts/bench/run-in-v070.sh scripts/bench/speaker_bank/cluster_oracle.py oracle --key 7af9b7dc8fba0d96 \\
        --set b3 --threshold 0.75 --out oracle.json

Exit 0 on success, 1 on a bank refusal.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
from scipy.spatial.distance import squareform

if __package__ in (None, ''):  # run as a script: put ``scripts/`` on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from speaker_bank import app_clustering, consume, recluster, store
from speaker_bank.errors import BankError

GOLDEN_SCHEMA = 'ot-cluster-golden/v1'
ORACLE_SCHEMA = 'ot-cluster-oracle/v1'
THRESHOLD = recluster.THRESHOLD


def first_appearance(labels: np.ndarray) -> list[int]:
    """Renumber ``labels`` by the position of each cluster's first member."""
    seen: dict[int, int] = {}
    return [seen.setdefault(int(label), len(seen)) for label in labels]


def cluster_max_distance(dist: np.ndarray, labels: Sequence[int]) -> list[float]:
    """Largest pairwise float32 distance inside each cluster (0 for a singleton), by label."""
    arr = np.asarray(labels)
    out = []
    for label in range(int(arr.max()) + 1):
        members = np.flatnonzero(arr == label)
        out.append(float(dist[np.ix_(members, members)].max()) if len(members) > 1 else 0.0)
    return out


def _flat(similarity: np.ndarray, threshold: float) -> list[int]:
    return first_appearance(app_clustering.complete_linkage_groups(similarity, threshold))


def golden_document(vectors: np.ndarray, thresholds: Sequence[float]) -> dict[str, Any]:
    """The ``ot-cluster-golden/v1`` document of ``vectors``."""
    similarity = app_clustering.similarity_matrix(vectors)
    dist = app_clustering.distance_matrix(similarity)
    z = app_clustering.complete_linkage(similarity)
    return {
        'schema': GOLDEN_SCHEMA,
        'n': int(len(vectors)),
        'condensed_f32': [float(x) for x in squareform(dist, checks=False)],
        'merge_heights': [float(h) for h in z[:, 2]],
        'cases': [{'threshold': t, 'labels': _flat(similarity, t)} for t in thresholds],
    }


def oracle_document(
    vectors: np.ndarray, threshold: float, recordings: list[dict[str, Any]], key_id: str
) -> dict[str, Any]:
    """The ``ot-cluster-oracle/v1`` document of one key set's vectors at ``threshold``."""
    similarity = app_clustering.similarity_matrix(vectors)
    dist = app_clustering.distance_matrix(similarity)
    z = app_clustering.complete_linkage(similarity)
    labels = _flat(similarity, threshold)
    cut = 1.0 - threshold
    return {
        'schema': ORACLE_SCHEMA,
        'key_id': key_id,
        'threshold': threshold,
        'recordings': recordings,
        'labels': labels,
        'cluster_max_distance': cluster_max_distance(dist, labels),
        'merge_heights_le_cut': [float(h) for h in z[:, 2] if h <= cut],
    }


def main(argv: Sequence[str] | None = None) -> int:
    """Write the golden or oracle document."""
    ap = argparse.ArgumentParser(description=(__doc__ or '').split('\n')[0])
    sub = ap.add_subparsers(dest='command', required=True)
    for name in ('golden', 'oracle'):
        p = sub.add_parser(name)
        p.add_argument('--key', required=True, help='key_id of a speaker or turn key set')
        p.add_argument('--recordings', help='comma-separated recording ids')
        p.add_argument('--out', type=Path, required=True)
        p.add_argument('--root', type=Path, help='bank root (default: the main checkout)')
        p.add_argument('--manifest', type=Path, default=store.DEFAULT_MANIFEST)
        p.add_argument('--keys', type=Path, default=store.DEFAULT_KEYS)
        if name == 'golden':
            p.add_argument('--thresholds', required=True, help='comma-separated raw cosines')
        else:
            p.add_argument('--threshold', type=float, default=THRESHOLD)
    args = ap.parse_args(argv)
    try:
        layout = store.Layout(args.root or store.default_root())
        wanted = set(args.recordings.split(',')) if args.recordings else None
        chosen = sorted(consume.recordings_of(layout, args.key, wanted), key=lambda c: c[1])
        consume.verify_read_set(layout, args.manifest, args.keys, args.key, chosen)
        vectors, ids = recluster.load_vectors(layout, args.key, chosen)
        if args.command == 'golden':
            doc = golden_document(vectors, [float(t) for t in args.thresholds.split(',')])
        else:
            counts = {rid: sum(1 for r, _ in ids if r == rid) for _, rid in chosen}
            recordings = [
                {
                    'dataset': d,
                    'id': r,
                    'rows': counts[r],
                    'safetensors_sha256': store.sha256_file(
                        layout.recording_file(args.key, d, r, 'safetensors')
                    ),
                }
                for d, r in chosen
            ]
            doc = oracle_document(vectors, args.threshold, recordings, args.key)
    except BankError as exc:
        print(f'cluster_oracle: {exc}', file=sys.stderr)
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(store.dump_json(doc))
    print(json.dumps({'command': args.command, 'n': len(vectors), 'out': str(args.out)}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
