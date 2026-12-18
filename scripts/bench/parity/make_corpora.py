#!/usr/bin/env python3
"""Generate the parity corpus manifests under docs/results/benchmark-corpus/ from MANIFEST.tsv.

The manifests use the ``corpus.json`` shape (``files[{uuid, filename, duration_s, size_mb,
tier}]``) so ``benchmark_parallel.py --corpus-file <manifest> --upload --audio-dir
/mnt/nas/datasets/speech`` uploads them unchanged. ``filename`` is the sub-path under the audio
dir, which ``bench_parallel.runner`` joins with ``Path(audio_dir) / filename``.

AMI and ICSI are CC BY 4.0: any published number must carry the citation recorded here.

Usage::

    python3 scripts/bench/parity/make_corpora.py [--manifest-tsv PATH] [--ladder-dir DIR] [--karpathy-dir DIR] [--out DIR]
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

if __package__ in (None, ''):  # run as a script: put ``scripts/`` on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bench_parallel.checkout import main_checkout

from parity import karpathy_ref

REPO = Path(__file__).resolve().parents[3]
DEFAULT_TSV = Path('/mnt/nas/datasets/speech/MANIFEST.tsv')
# The git-ignored benchmark/ tree lives in the main checkout, also when run from a worktree.
BENCHMARK = main_checkout(REPO) / 'benchmark'
DEFAULT_LADDER = BENCHMARK / 'test_audio'
DEFAULT_KARPATHY = BENCHMARK / 'diarization-boundary' / 'karpathy' / 'karpathy_kwSVtQ7dziU'
DEFAULT_OUT = REPO / 'docs' / 'results' / 'benchmark-corpus'
_NAMESPACE = uuid.UUID('7a1f5c84-0c3e-4b1d-9a55-6f0b2e9d3a10')
ICSI_RULE = 'sorted by meeting_id, every 9th starting at index 0 (first 8)'
TONIGHT_RULE = 'sorted by recording_id, every other one starting at index 0'
#: Timing set of the one-night paper run (the research benchmark design notes).
TIMING_T3_RULE = (
    'session a of the two shortest AMI scenario series (IS1009, ES2004) plus the shortest '
    'recording of paper_tonight_icsi4'
)
TIMING_T3_IDS = ('IS1009a', 'ES2004a', 'Bro011')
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
    icsi4 = icsi[0::9][:8][0::2]
    by_id = {e['recording_id']: e for e in ami_test + icsi}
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
        'paper_tonight_ami8.json': _manifest(
            'Paper run, AMI test subset (8 meetings)',
            'P',
            ami_test[0::2],
            rule=TONIGHT_RULE,
            **meta,
        ),
        'paper_tonight_icsi4.json': _manifest(
            'Paper run, ICSI subset (4 meetings)', 'P', icsi4, rule=TONIGHT_RULE, **meta
        ),
        'paper_timing_t3.json': _manifest(
            'Paper run, timing set T3 (3 recordings)',
            'P',
            [by_id[i] for i in TIMING_T3_IDS],
            rule=TIMING_T3_RULE,
            **meta,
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


def _karpathy(directory: Path) -> dict[str, dict]:
    """The Karpathy hand-labelled recording and its first-ten-minute cut, acceptance only."""
    files = {}
    for recording, audio in karpathy_ref.RECORDINGS.items():
        path = directory / audio
        digest = hashlib.sha256()
        with path.open('rb') as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b''):
                digest.update(chunk)
        files[recording] = {
            'uuid': str(uuid.uuid5(_NAMESPACE, f'karpathy/{recording}')),
            'recording_id': recording,
            'dataset': 'karpathy',
            'split': '-',
            'filename': audio,
            'duration_s': round(karpathy_ref.wav_seconds(path), 3),
            'size_mb': round(path.stat().st_size / (1024 * 1024)),
            'sha256': digest.hexdigest(),
            'reference_rttm': 'reference.rttm',
            'reference_words': 'reference.words.json',
            'tier': 1,
        }
    note = 'Acceptance fixture only: a gate reads it, nothing is tuned on it. Audio root is the Karpathy directory.'
    return {
        'parity_karpathy.json': _manifest(
            'Karpathy hand-labelled recording (acceptance only)',
            'A',
            [files['karpathy_full']],
            note=note,
        ),
        'parity_karpathy_10m.json': _manifest(
            'Karpathy first ten minutes (acceptance only)', 'A', [files['karpathy_10m']], note=note
        ),
    }


def build(tsv: Path, ladder_dir: Path, karpathy_dir: Path) -> dict[str, dict]:
    """Return ``{filename: manifest}`` for every parity corpus."""
    with tsv.open() as fh:
        rows = list(csv.DictReader(fh, delimiter='\t'))
    return {
        **_meeting_corpus(rows),
        'parity_ladder.json': _ladder(ladder_dir),
        **_karpathy(karpathy_dir),
    }


def main() -> int:
    """Write the corpus manifests to the output directory and print their sizes."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--manifest-tsv', type=Path, default=DEFAULT_TSV)
    parser.add_argument('--ladder-dir', type=Path, default=DEFAULT_LADDER)
    parser.add_argument('--karpathy-dir', type=Path, default=DEFAULT_KARPATHY)
    parser.add_argument('--out', type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    for name, manifest in build(args.manifest_tsv, args.ladder_dir, args.karpathy_dir).items():
        (args.out / name).write_text(json.dumps(manifest, indent=2) + '\n')
        print(f'{name}: {len(manifest["files"])} files, {manifest["total_audio_h"]} h')
    return 0


if __name__ == '__main__':
    sys.exit(main())
