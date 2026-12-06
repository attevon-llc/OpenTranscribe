#!/usr/bin/env python3
"""Swap clusterings under one set of stored embeddings (plan rows W-3, W-4, W-5).

Takes a ``chunk`` key set of the bank (the embeddings and binarised segmentations one producer
wrote, never recomputed) and runs each requested *cell* over every recording of it:

    pyannote                      the PyAnnote fork's VBxClustering (scipy linkage, float64)
    pyannote:root-height          same, flat cut by speakrs' root-height rule      (W-4)
    pyannote:scipy:f32            same, centroid linkage in float32                (W-5)
    rust                          speakrs, through `diar_bank cluster` (lane RC-3)  (W-3)

Run with ``backend/venv/bin/python``; CPU only (CUDA is hidden before torch loads). Reports, per
recording and pooled: each cell's cluster count; the agreement of every pair of cells' hard
clusters on active (chunk, speaker) slots after optimal label mapping; the count of AHC training
rows whose label differs between pyannote cells; and, with ``--refs``, each cell's DER and JER.

    backend/venv/bin/python scripts/speaker_bank/swap.py --emb a0851d95e15795e9 \\
        --cell pyannote --cell pyannote:root-height --cell pyannote:scipy:f32 --out swap_w4.json

The bank's own ``hard_clusters`` (what the producer stored) join as the ``stored`` column. Exit 0
on success, 1 on a refusal (missing key, missing PLDA, a failed Rust run), 2 on misuse.
"""

from __future__ import annotations

import argparse
import itertools
import os
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

if __package__ in (None, ''):  # run as a script: put ``scripts/`` on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from speaker_bank import cluster_cells, store
from speaker_bank.agreement import differing_slots, matched_slots
from speaker_bank.errors import BankError

SCHEMA = 'ot-speaker-bank-swap/v1'
STORED = 'stored'
DEFAULT_REFS = store.main_checkout() / 'benchmark' / 'parity_refs'
DEFAULT_RTTM_ROOT = Path('/mnt/nas/datasets/speech')


def _recordings(
    layout: store.Layout, key_id: str, wanted: set[str] | None
) -> list[tuple[str, str]]:
    key_dir = layout.key_dir(key_id)
    if not key_dir.is_dir():
        raise BankError(f'{key_dir} does not exist: no key set {key_id}')
    found = sorted(
        (p.parent.name, p.name.removesuffix('.safetensors'))
        for p in key_dir.glob('*/*.safetensors')
    )
    chosen = [(d, r) for d, r in found if wanted is None or r in wanted]
    missing = (wanted or set()) - {r for _, r in chosen}
    if missing or not chosen:
        raise BankError(f'key {key_id} has no recordings {sorted(missing) or "at all"}')
    return chosen


def _der(
    turns: list[tuple[float, float, str]], dataset: str, rid: str, refs: Path, rttm_root: Path
) -> dict[str, Any]:
    from parity import diar_metrics
    from parity.schema import Hypothesis, Turn, load_reference

    ref = load_reference(refs / dataset / f'{rid}.json')
    hyp = Hypothesis(rid, 'swap', (), tuple(Turn(a, b, s) for a, b, s in turns), None)
    counts = diar_metrics.count_recording(
        ref, hyp, [rttm_root, *([ref.source_dir] if ref.source_dir else [])]
    )
    summary = diar_metrics.summarize([counts])
    return {k: summary[k]['value'] for k in ('der_collar_0.25', 'der_collar_0', 'jer')}


def run_recording(
    art: cluster_cells.Artifacts,
    specs: list[cluster_cells.CellSpec],
    args: argparse.Namespace,
    dataset: str,
    rid: str,
    work_dir: Path,
) -> dict[str, Any]:
    """Every cell, every pairwise agreement and (optionally) every DER for one recording."""
    active = art.active
    hard: dict[str, Any] = {}
    ahc: dict[str, Any] = {}
    cells: dict[str, Any] = {}
    if 'hard_clusters' in art.stored:
        hard[STORED] = art.stored['hard_clusters']
    for spec in specs:
        out = cluster_cells.run_cell(art, spec, args.plda_dir, args.rust_command, work_dir)
        hard[spec.label] = out.hard_clusters
        if out.ahc is not None:
            ahc[spec.label] = out.ahc
    for name, clusters in hard.items():
        cells[name] = {'n_clusters': int(len(set(clusters[active].tolist())))}
        if args.refs:
            turns = cluster_cells.turns_from_clusters(art, clusters)
            cells[name].update(_der(turns, dataset, rid, args.refs, args.rttm_root))
    agreement = {
        f'{a}|{b}': {
            'matched': matched_slots(hard[a][active], hard[b][active]),
            'slots': int(active.sum()),
        }
        for a, b in itertools.combinations(hard, 2)
    }
    return {
        'chunks': int(active.shape[0]),
        'active_slots': int(active.sum()),
        'cells': cells,
        'agreement': agreement,
        'ahc': {
            'training_rows': int(len(next(iter(ahc.values())))) if ahc else 0,
            'clusters': {name: int(labels.max() + 1) for name, labels in ahc.items()},
            'differing_rows': {
                f'{a}|{b}': differing_slots(ahc[a], ahc[b])
                for a, b in itertools.combinations(ahc, 2)
            },
        },
    }


def _pool(per_recording: dict[str, dict[str, Any]]) -> dict[str, Any]:
    pooled: dict[str, dict[str, float]] = {}
    ahc: dict[str, int] = {}
    for rec in per_recording.values():
        for pair, v in rec['agreement'].items():
            slot = pooled.setdefault(pair, {'matched': 0, 'slots': 0})
            slot['matched'] += v['matched']
            slot['slots'] += v['slots']
        for pair, n in rec['ahc']['differing_rows'].items():
            ahc[pair] = ahc.get(pair, 0) + n
    for v in pooled.values():
        v['agreement'] = v['matched'] / v['slots'] if v['slots'] else None
    return {'agreement': pooled, 'ahc_differing_rows': ahc}


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=(__doc__ or '').split('\n')[0])
    ap.add_argument('--emb', required=True, help='key_id of the chunk key set to cluster')
    ap.add_argument(
        '--cell',
        action='append',
        help='engine[:rule[:dtype]], repeatable (default: pyannote and rust)',
    )
    ap.add_argument(
        '--recordings', help='comma-separated recording ids (default: every one in the key)'
    )
    ap.add_argument('--out', type=Path, required=True, help='report JSON to write')
    ap.add_argument(
        '--root', type=Path, help='bank root (default: the main checkout benchmark/speaker_bank)'
    )
    ap.add_argument(
        '--plda-dir', type=Path, help='community-1 plda/ folder (default: the cached snapshot)'
    )
    ap.add_argument(
        '--rust-command',
        default=cluster_cells.DEFAULT_RUST_COMMAND,
        help='the diar_bank cluster command',
    )
    ap.add_argument(
        '--refs',
        type=Path,
        nargs='?',
        const=DEFAULT_REFS,
        help='ot-parity-ref/v1 tree: also score DER and JER',
    )
    ap.add_argument('--manifest', type=Path, default=store.DEFAULT_MANIFEST)
    ap.add_argument('--keys', type=Path, default=store.DEFAULT_KEYS)
    ap.add_argument('--rttm-root', type=Path, default=DEFAULT_RTTM_ROOT)
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    os.environ['CUDA_VISIBLE_DEVICES'] = ''  # CPU only; torch is imported lazily, after this
    try:
        specs = [cluster_cells.parse_cell(c) for c in (args.cell or ['pyannote', 'rust'])]
        if len({s.label for s in specs}) != len(specs):
            raise BankError('the same cell was asked for twice')
        if args.plda_dir is None:
            from speaker_bank.producers.community1 import snapshot_dir

            args.plda_dir = snapshot_dir() / 'plda'
        layout = store.Layout(args.root or store.default_root())
        problems = store.verify(layout, args.manifest, args.keys, prefixes=(f'sets/{args.emb}/',))
        if problems:
            raise BankError(
                'the key set differs from the committed manifest: ' + '; '.join(problems)
            )
        wanted = set(args.recordings.split(',')) if args.recordings else None
        report: dict[str, Any] = {
            'schema': SCHEMA,
            'emb_key_id': args.emb,
            'cells': [s.label for s in specs],
        }
        per_recording: dict[str, dict[str, Any]] = {}
        with tempfile.TemporaryDirectory(prefix='ot-swap.') as work:
            for dataset, rid in _recordings(layout, args.emb, wanted):
                art = cluster_cells.load_artifacts(layout, args.emb, dataset, rid)
                per_recording[f'{dataset}:{rid}'] = run_recording(
                    art, specs, args, dataset, rid, Path(work)
                )
    except BankError as exc:
        print(f'swap: {exc}', file=sys.stderr)
        return 1
    report['recordings'] = per_recording
    report['pooled'] = _pool(per_recording)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(store.dump_json(report))
    for pair, v in report['pooled']['agreement'].items():
        print(f'{pair}: {v["matched"]}/{v["slots"]} slots agree ({v["agreement"]:.4%})')
    for pair, n in report['pooled']['ahc_differing_rows'].items():
        print(f'{pair}: {n} AHC training rows differ')
    return 0


if __name__ == '__main__':
    sys.exit(main())
