#!/usr/bin/env python3
r"""G2 fairness: how much of its solo speed does the shortest ladder file keep inside a mix?

Reads two finished ``benchmark_parallel.py`` runs (their ``metrics.json``): the shortest file
alone, then the same file inside a concurrency-8 mix. A file's speed is its audio seconds over its
own wall seconds (``duration_s / wall_elapsed_s``); the fairness ratio is ``mix / solo``. v0.7.0
falls to about 13% on the A6000; the gate (``fairness.short_file_ratio_min`` in
``docs/results/benchmark-corpus/parity_thresholds.json``) is 0.40.

    python3 scripts/bench/bench_parallel/fairness.py --solo RUN_A/metrics.json --mix RUN_B/metrics.json \
        --system v080-w2-whisper --out fairness.json
    python3 scripts/bench/parity_gate.py --scores fairness.json --family fairness \
        --thresholds docs/results/benchmark-corpus/parity_thresholds.json

The two runs are refused (exit 2, never a ratio) when they are not comparable: another commit or
card, a mix that was not run at the requested concurrency, a file that did not complete, or a file
the Python path served when the engine was asked to (``asr_provenance``). Standard library only.
Exit 0 on success, 2 on bad or incomparable input.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

SCORE_SCHEMA = 'ot-parity-score/v1'
DECIMALS = 6


class FairnessError(Exception):
    """The two runs cannot be compared: exit code 2."""


def _load(path: Path) -> dict[str, Any]:
    try:
        doc: dict[str, Any] = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise FairnessError(f'cannot read {path}: {exc}') from exc
    if not isinstance(doc.get('files'), list):
        raise FairnessError(f'{path}: no "files" list')
    return doc


def _card(doc: dict[str, Any], where: str) -> tuple[str, str | None]:
    ident = doc.get('identity') or {}
    gpu = ident.get('gpu')
    if not ident.get('commit') or not gpu or not gpu.get('pci_bus_id'):
        raise FairnessError(f'{where}: metrics.json records no commit and GPU identity')
    return ident['commit'], gpu['pci_bus_id']


def _speed(rec: dict[str, Any], where: str) -> float:
    if rec.get('status') != 'completed':
        raise FairnessError(f'{where}: {rec.get("filename")} is {rec.get("status")!r}')
    duration, wall = rec.get('duration_s'), rec.get('wall_elapsed_s')
    if not duration or not wall or wall <= 0:
        raise FairnessError(f'{where}: {rec.get("filename")} has no duration or wall time')
    return float(duration) / float(wall)


def fairness(solo: dict[str, Any], mix: dict[str, Any], concurrency: int, name: str = '') -> dict:
    """The solo and mixed speed of one file and their ratio; raises ``FairnessError``."""
    if _card(solo, 'solo') != _card(mix, 'mix'):
        raise FairnessError('solo and mix ran on another commit or card')
    for where, doc in (('solo', solo), ('mix', mix)):
        if doc.get('asr_provenance', 'yes') != 'yes':
            raise FairnessError(f'{where}: a file was not served by the requested engine')
    in_mix = [r for r in mix['files'] if r.get('batch_size') == concurrency]
    if len(in_mix) != concurrency:
        raise FairnessError(f'mix: {len(in_mix)} files at batch size {concurrency}, need that many')
    pick = name or min(in_mix, key=lambda r: r.get('duration_s') or float('inf'))['filename']
    mixed = [r for r in in_mix if r['filename'] == pick]
    alone = [r for r in solo['files'] if r['filename'] == pick and r.get('batch_size') == 1]
    if len(mixed) != 1 or len(alone) != 1:
        raise FairnessError(f'{pick}: must appear once in the mix and once solo')
    solo_rtf, mix_rtf = _speed(alone[0], 'solo'), _speed(mixed[0], 'mix')
    return {
        'filename': pick,
        'solo_rtf': solo_rtf,
        'mix_rtf': mix_rtf,
        'ratio': mix_rtf / solo_rtf,
        'run': mix['identity'],
    }


def score_text(result: dict[str, Any], system: str, concurrency: int) -> str:
    """Render one fairness result as a parity-score JSON document."""

    def m(value: float) -> dict[str, Any]:
        return {'value': round(value, DECIMALS) + 0.0, 'n': 1}

    doc = {
        'schema': SCORE_SCHEMA,
        'kind': 'fairness',
        'system': system,
        'n_recordings': 1,
        'aggregate': {
            'short_file_ratio': m(result['ratio']),
            'solo_rtf': m(result['solo_rtf']),
            'mix_rtf': m(result['mix_rtf']),
        },
        'file': result['filename'],
        'concurrency': concurrency,
        'run': result['run'],
        'recordings': {},
        'regions': {},
    }
    return json.dumps(doc, sort_keys=True, indent=2, ensure_ascii=False) + '\n'


def main(argv: list[str] | None = None) -> int:
    """Compare a solo run with a mixed run and write the fairness score file."""
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--solo', type=Path, required=True, help='metrics.json of the solo run')
    ap.add_argument('--mix', type=Path, required=True, help='metrics.json of the mixed run')
    ap.add_argument('--concurrency', type=int, default=8)
    ap.add_argument('--file', default='', help='corpus filename; default: the shortest in the mix')
    ap.add_argument('--system', required=True)
    ap.add_argument('--out', type=Path, required=True)
    args = ap.parse_args(argv)
    try:
        result = fairness(_load(args.solo), _load(args.mix), args.concurrency, args.file)
    except FairnessError as exc:
        print(f'fairness: {exc}', file=sys.stderr)
        return 2
    args.out.write_text(score_text(result, args.system, args.concurrency))
    print(f'{result["filename"]}: solo {result["solo_rtf"]:.1f}x, mix {result["mix_rtf"]:.1f}x, '
          f'ratio {result["ratio"]:.3f}')  # fmt: skip
    return 0


if __name__ == '__main__':
    sys.exit(main())
