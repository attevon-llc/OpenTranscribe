#!/usr/bin/env python3
"""Generate the parity corpus manifests under docs/benchmark-corpus/ from MANIFEST.tsv.

The manifests use the ``corpus.json`` shape (``files[{uuid, filename, duration_s, size_mb,
tier}]``) so ``benchmark_parallel.py --corpus-file <manifest> --upload --audio-dir
/mnt/nas/datasets/speech`` uploads them unchanged. ``filename`` is the sub-path under the audio
dir, which ``bench_parallel.runner`` joins with ``Path(audio_dir) / filename``.

AMI and ICSI are CC BY 4.0: any published number must carry the citation recorded here.

Usage::

    python3 scripts/parity/make_corpora.py [--manifest-tsv PATH] [--ladder-dir DIR] [--out DIR]
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEFAULT_TSV = Path('/mnt/nas/datasets/speech/MANIFEST.tsv')
DEFAULT_LADDER = Path('/mnt/nvm/repos/transcribe-app/benchmark/test_audio')
DEFAULT_OUT = REPO / 'docs' / 'benchmark-corpus'
_NAMESPACE = uuid.UUID('7a1f5c84-0c3e-4b1d-9a55-6f0b2e9d3a10')
ICSI_RULE = 'sorted by meeting_id, every 9th starting at index 0 (first 8)'
_LADDER_RE = re.compile(r'^(?P<h>[\d.]+)h_(?P<s>\d+)s\.wav$')

LICENCE = 'CC BY 4.0'
CITATION = (
    'Audio and transcripts from the AMI Meeting Corpus (Carletta et al., 2005) and the ICSI '
    'Meeting Corpus (Janin et al., 2003), University of Edinburgh, CC BY 4.0 '
    '(https://creativecommons.org/licenses/by/4.0/); full references in '
    '/mnt/nas/datasets/speech/README.md.'
)
_TIERS = {'1': {'label': 'Parity', 'range': 'see gate_tier'}}


def _entry(row: dict[str, str]) -> dict:
    size = int(row['bytes'])
    return {
        'uuid': str(uuid.uuid5(_NAMESPACE, f'{row["dataset"]}/{row["meeting_id"]}')),
        'recording_id': row['meeting_id'],
        'dataset': row['dataset'],
        'split': row['split'],
        'filename': row['audio_path'],
        'duration_s': round(float(row['duration_s']), 3),
        'size_mb': round(size / (1024 * 1024)),
        'sha256': row['sha256'],
        'n_speakers': int(row['n_speakers']),
        'reference_rttm': row['reference_rttm'],
        'reference_txt': row['reference_txt'],
        'tier': 1,
    }


def _manifest(name: str, gate_tier: str, files: list[dict], **extra: object) -> dict:
    return {
        'version': 'parity-2026-12-04',
        'name': name,
        'gate_tier': gate_tier,
        'tiers': _TIERS,
        'total_audio_h': round(sum(f['duration_s'] for f in files) / 3600, 2),
        'files': files,
        **extra,
    }


def _meeting_corpus(rows: list[dict[str, str]]) -> dict[str, dict]:
    entries = sorted((_entry(r) for r in rows), key=lambda e: (e['dataset'], e['recording_id']))
    ami_test = [e for e in entries if e['dataset'] == 'ami' and e['split'] == 'test']
    icsi = [e for e in entries if e['dataset'] == 'icsi']
    meta = {'licence': LICENCE, 'citation': CITATION}
    return {
        'parity_ami_test16.json': _manifest(
            'AMI test split (16 meetings), Tier S gate set', 'S', ami_test, **meta
        ),
        'parity_icsi_s8.json': _manifest(
            'ICSI subset (8 meetings), Tier S gate set', 'S', icsi[0::9][:8], rule=ICSI_RULE, **meta
        ),
        'parity_full.json': _manifest(
            'AMI + ICSI full, Tier F (G0 and G3 only)', 'F', entries, **meta
        ),
    }


def _ladder(ladder_dir: Path) -> dict:
    files = []
    for path in sorted(ladder_dir.glob('*h_*s.wav'), key=lambda p: float(p.name.split('h_')[0])):
        match = _LADDER_RE.match(path.name)
        if not match:
            continue
        digest = hashlib.sha256()
        with path.open('rb') as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b''):
                digest.update(chunk)
        files.append(
            {
                'uuid': str(uuid.uuid5(_NAMESPACE, f'ladder/{path.name}')),
                'recording_id': path.stem,
                'dataset': 'ladder',
                'split': '-',
                'filename': path.name,
                'duration_s': float(match['s']),
                'size_mb': round(path.stat().st_size / (1024 * 1024)),
                'sha256': digest.hexdigest(),
                'tier': 1,
            }
        )
    return _manifest('Duration ladder (speed only, no references)', 'ladder', files)


def build(tsv: Path, ladder_dir: Path) -> dict[str, dict]:
    """Return ``{filename: manifest}`` for every parity corpus."""
    with tsv.open() as fh:
        rows = list(csv.DictReader(fh, delimiter='\t'))
    return {**_meeting_corpus(rows), 'parity_ladder.json': _ladder(ladder_dir)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--manifest-tsv', type=Path, default=DEFAULT_TSV)
    parser.add_argument('--ladder-dir', type=Path, default=DEFAULT_LADDER)
    parser.add_argument('--out', type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    for name, manifest in build(args.manifest_tsv, args.ladder_dir).items():
        (args.out / name).write_text(json.dumps(manifest, indent=2) + '\n')
        print(f'{name}: {len(manifest["files"])} files, {manifest["total_audio_h"]} h')
    return 0


if __name__ == '__main__':
    sys.exit(main())
