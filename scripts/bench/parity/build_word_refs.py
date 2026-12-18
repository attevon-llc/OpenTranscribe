#!/usr/bin/env python3
"""Write ``ot-parity-ref/v1`` word references for AMI / ICSI.

Reads ``MANIFEST.tsv`` (audio duration and reference RTTM path per meeting) and the read-only NXT
annotations, writes one ``<meeting>.json`` per meeting under ``--out-dir`` (git-ignored, large)
and checks them against a committed ``sha256sum``-style manifest so a reference set stays pinned.

By default the run VERIFIES: it builds the references, compares their digests with the committed
manifest and exits 1 naming every file that differs, is missing or is unexpected. The manifest is
rewritten only by an explicit ``--write-manifest``, used when the references are deliberately
regenerated (then commit the manifest change on its own).

    python3 scripts/bench/parity/build_word_refs.py --corpus all
    python3 scripts/bench/parity/build_word_refs.py --corpus ami --meetings ES2004a,ES2004b
    python3 scripts/bench/parity/build_word_refs.py --corpus karpathy   # acceptance fixture, never tuned on

AMI and ICSI are CC BY 4.0: any published number built on these references must carry the
citation in ``/mnt/nas/datasets/speech/README.md``.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

if __package__ in (None, ''):  # run as a script: put ``scripts/`` on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bench_parallel.checkout import main_checkout

from parity import ami_nxt, icsi_nxt, karpathy_ref
from parity._reuse import REPO_ROOT
from parity.schema import parse_reference

DATASETS = Path('/mnt/nas/datasets/speech')
AMI_ANN = Path('/mnt/nas/opentranscribe-benchmarks/ami/ami_public_manual_1.6.2')
ICSI_ANN = Path('/mnt/nas/opentranscribe-benchmarks/icsi/ICSI_plus_NXT/ICSIplus')
# The git-ignored benchmark/ tree lives in the main checkout, also when run from a worktree.
BENCHMARK = main_checkout(REPO_ROOT) / 'benchmark'
DEFAULT_OUT = BENCHMARK / 'parity_refs'
DEFAULT_SHA_MANIFEST = REPO_ROOT / 'docs' / 'results' / 'benchmark-corpus' / 'parity_refs.sha256'
KARPATHY_DIR = BENCHMARK / 'diarization-boundary' / 'karpathy' / 'karpathy_kwSVtQ7dziU'
DEFAULT_KARPATHY_SHA_MANIFEST = (
    REPO_ROOT / 'docs' / 'results' / 'benchmark-corpus' / 'parity_refs_karpathy.sha256'
)

_BUILDERS: dict[str, tuple[Callable[..., dict[str, Any]], Path]] = {
    'ami': (ami_nxt.build_reference, AMI_ANN),
    'icsi': (icsi_nxt.build_reference, ICSI_ANN),
}


def manifest_rows(manifest: Path, corpora: list[str]) -> list[dict[str, str]]:
    """Return manifest rows for the chosen corpora, sorted by dataset and meeting id."""
    with manifest.open(encoding='utf-8', newline='') as fh:
        rows = [r for r in csv.DictReader(fh, delimiter='\t') if r['dataset'] in corpora]
    return sorted(rows, key=lambda r: (r['dataset'], r['meeting_id']))


def dump(doc: dict[str, Any]) -> bytes:
    """Canonical bytes: sorted keys, compact separators, trailing newline."""
    return (
        json.dumps(doc, sort_keys=True, separators=(',', ':'), ensure_ascii=False) + '\n'
    ).encode()


def build_all(rows: list[dict[str, str]], out_dir: Path) -> list[tuple[str, str]]:
    """Write every reference; return ``(sha256, relative path)`` pairs in manifest order."""
    digests: list[tuple[str, str]] = []
    for row in rows:
        corpus, meeting = row['dataset'], row['meeting_id']
        build, ann_root = _BUILDERS[corpus]
        doc = build(
            meeting, ann_root, turns_rttm=row['reference_rttm'], duration_s=float(row['duration_s'])
        )
        parse_reference(doc)
        payload = dump(doc)
        target = out_dir / corpus / f'{meeting}.json'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        digests.append((hashlib.sha256(payload).hexdigest(), f'{corpus}/{meeting}.json'))
    return digests


def build_karpathy(directory: Path, out_dir: Path) -> list[tuple[str, str]]:
    """Write the Karpathy references (full recording and 10-minute cut); return their digests."""
    digests: list[tuple[str, str]] = []
    for recording, doc in karpathy_ref.build_references(directory).items():
        parse_reference(doc)
        payload = dump(doc)
        target = out_dir / karpathy_ref.CORPUS / f'{recording}.json'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        digests.append(
            (hashlib.sha256(payload).hexdigest(), f'{karpathy_ref.CORPUS}/{recording}.json')
        )
    return digests


def read_manifest(path: Path) -> dict[str, str]:
    """``{relative path: sha256}`` from a ``sha256sum``-style manifest."""
    pinned: dict[str, str] = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        digest, _, rel = line.partition('  ')
        if digest and rel:
            pinned[rel] = digest
    return pinned


def verify_digests(
    digests: list[tuple[str, str]], manifest: Path, *, partial: bool = False
) -> list[str]:
    """Problems between built ``digests`` and the committed ``manifest`` (empty = identical).

    ``partial`` (a ``--meetings`` subset) skips the "pinned but not built" check.
    """
    if not manifest.is_file():
        return [f'manifest not found: {manifest}']
    pinned = read_manifest(manifest)
    built = {rel: digest for digest, rel in digests}
    problems = [
        f'MISMATCH {rel}' for rel, d in sorted(built.items()) if rel in pinned and pinned[rel] != d
    ]
    problems += [f'NOT PINNED {rel}' for rel in sorted(built.keys() - pinned.keys())]
    if not partial:
        problems += [f'NOT BUILT {rel}' for rel in sorted(pinned.keys() - built.keys())]
    return problems


def _finish(
    digests: list[tuple[str, str]], manifest: Path, args: argparse.Namespace, *, partial: bool
) -> int:
    if args.write_manifest:
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(''.join(f'{d}  {p}\n' for d, p in digests), encoding='utf-8')
        print(
            f'wrote {len(digests)} references under {args.out_dir}; manifest {manifest} rewritten'
        )
        return 0
    problems = verify_digests(digests, manifest, partial=partial)
    if problems:
        print(f'references differ from {manifest}:', file=sys.stderr)
        for line in problems:
            print(f'  {line}', file=sys.stderr)
        print('regenerate deliberately with --write-manifest', file=sys.stderr)
        return 1
    print(f'verified {len(digests)} references under {args.out_dir} against {manifest}')
    return 0


def main(argv: list[str] | None = None) -> int:
    """Build the word reference files for the requested corpora and return an exit code."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument('--corpus', choices=['ami', 'icsi', 'karpathy', 'all'], default='all')
    ap.add_argument('--karpathy-dir', type=Path, default=KARPATHY_DIR)
    ap.add_argument('--meetings', help='comma-separated meeting ids (default: every meeting)')
    ap.add_argument('--manifest', type=Path, default=DATASETS / 'MANIFEST.tsv')
    ap.add_argument('--out-dir', type=Path, default=DEFAULT_OUT)
    ap.add_argument('--sha-manifest', type=Path, default=DEFAULT_SHA_MANIFEST)
    ap.add_argument('--karpathy-sha-manifest', type=Path, default=DEFAULT_KARPATHY_SHA_MANIFEST)
    ap.add_argument(
        '--write-manifest',
        action='store_true',
        help='rewrite the sha manifest from this build (deliberate regeneration only; '
        'the default verifies against it)',
    )
    args = ap.parse_args(argv)

    if args.corpus == 'karpathy':
        digests = build_karpathy(args.karpathy_dir, args.out_dir)
        return _finish(digests, args.karpathy_sha_manifest, args, partial=False)
    corpora = ['ami', 'icsi'] if args.corpus == 'all' else [args.corpus]
    rows = manifest_rows(args.manifest, corpora)
    if args.meetings:
        wanted = set(args.meetings.split(','))
        rows = [r for r in rows if r['meeting_id'] in wanted]
        missing = wanted - {r['meeting_id'] for r in rows}
        if missing:
            print(f'unknown meetings: {sorted(missing)}', file=sys.stderr)
            return 2
    bad = [r['meeting_id'] for r in rows if r['duration_s'] in ('NA', '')]
    if bad:
        print(f'no audio duration in the manifest for: {bad}', file=sys.stderr)
        return 2
    digests = build_all(rows, args.out_dir)
    if args.write_manifest and args.meetings:
        print('--write-manifest needs every meeting: drop --meetings', file=sys.stderr)
        return 2
    return _finish(digests, args.sha_manifest, args, partial=bool(args.meetings))


if __name__ == '__main__':
    sys.exit(main())
