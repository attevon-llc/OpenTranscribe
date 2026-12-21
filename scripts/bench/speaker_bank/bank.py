#!/usr/bin/env python3
"""The speaker bank: verify (default), plan, export and list.

Embeddings, reference labels and v0.7.0's outputs for the labelled voice sets are computed once,
stored under the main checkout's git-ignored ``benchmark/speaker_bank/`` and pinned by the
committed ``docs/results/benchmark-corpus/speaker_bank.sha256``. Nothing is overwritten and nothing is
recomputed: a new model, policy or producer is a new ``key_id`` directory.

    backend/venv/bin/python scripts/bench/speaker_bank/bank.py                      # verify: exit 1 on any mismatch
    backend/venv/bin/python scripts/bench/speaker_bank/bank.py verify --key 0123456789abcdef
    backend/venv/bin/python scripts/bench/speaker_bank/bank.py plan --set small     # what export would compute
    backend/venv/bin/python scripts/bench/speaker_bank/bank.py export --set small --producers reference --device cpu
    backend/venv/bin/python scripts/bench/speaker_bank/bank.py export --set small --labels-only
    backend/venv/bin/python scripts/bench/speaker_bank/bank.py ls
    backend/venv/bin/python scripts/bench/speaker_bank/bank.py recordings --set small   # TSV for the engine example

Global options (--root, --manifest, --keys, --sets) come before the command. GPU producers are driven by ``scripts/bench/speaker_bank/run-bank.sh`` (host lock, GPU guard, verify
before and after). AMI and ICSI are CC BY 4.0; cite them as in ``/mnt/nas/datasets/speech/README.md``.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ''):  # run as a script: put ``scripts/`` on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from speaker_bank import catalog, exporter, store
from speaker_bank.errors import BankError
from speaker_bank.producers import PRODUCER_NAMES, build_producer


def _layout(args: argparse.Namespace) -> store.Layout:
    return store.Layout((args.root or store.default_root()).resolve())


def _prefixes(args: argparse.Namespace) -> tuple[str, ...]:
    keys = [f'sets/{k}/' for k in args.key or ()]
    return tuple(keys + (['labels/'] if args.key and args.labels else []))


def cmd_verify(args: argparse.Namespace) -> int:
    """Verify the bank against its manifest, or pin new files with ``--write-manifest``."""
    layout = _layout(args)
    if args.write_manifest:
        new = store.append_manifest(layout, args.manifest, args.keys)
        print(f'pinned {len(new)} new files in {args.manifest}; commit it on its own')
        return 0
    problems = store.verify(layout, args.manifest, args.keys, prefixes=_prefixes(args))
    if problems:
        print(f'{layout.root} differs from {args.manifest}:', file=sys.stderr)
        for line in problems:
            print(f'  {line}', file=sys.stderr)
        print(
            'a pinned file is never rewritten; pin new files with --write-manifest', file=sys.stderr
        )
        return 1
    print(f'verified {layout.root} against {args.manifest}')
    return 0


def _recordings(args: argparse.Namespace) -> list[catalog.Recording]:
    return list(catalog.resolve_set(args.set, catalog.load_sets(args.sets), catalog.load_catalog()))


def _known_keys(layout: store.Layout, keys_path: Path) -> dict[str, dict[str, Any]]:
    """Every key document the bank knows: the committed ones and those on disk."""
    known: dict[str, dict[str, Any]] = {}
    if keys_path.is_file():
        known.update(json.loads(keys_path.read_text(encoding='utf-8')))
    for path in (layout.root / 'sets').glob('*/KEY.json'):
        known[path.parent.name] = json.loads(path.read_text(encoding='utf-8'))
    return known


def cmd_plan(args: argparse.Namespace) -> int:
    """Print which recordings and keys a run would produce, without producing anything."""
    layout = _layout(args)
    recordings = _recordings(args)
    unlabelled = [
        r.key for r in recordings if not layout.labels(r.dataset, r.recording_id).is_file()
    ]
    print(f'set {args.set}: {len(recordings)} recordings, {len(unlabelled)} without labels')
    wanted = set(args.producers.split(',')) if args.producers else set(PRODUCER_NAMES)
    shown = 0
    for key_id, doc in sorted(_known_keys(layout, args.keys).items()):
        ident = doc['identity']
        if ident['producer'] not in wanted:
            continue
        shown += 1
        missing = exporter.missing_pairs(layout, recordings, [key_id])[key_id]
        print(f'  {key_id} {ident["producer"]}/{ident["kind"]}: {len(missing)} missing')
        for key in missing:
            print(f'    {key}')
    if not shown:
        print('  no key set exists for these producers yet: `export` creates it')
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    """Export the bank after confirming it still matches its manifest."""
    layout = _layout(args)
    recordings = _recordings(args)
    problems = store.verify(layout, args.manifest, args.keys, prefixes=())
    bad = [p for p in problems if p.startswith(('MISMATCH', 'BAD KEY'))]
    if bad:
        print(
            'the bank differs from its manifest, refusing to export:',
            *bad,
            sep='\n  ',
            file=sys.stderr,
        )
        return 1
    labels = exporter.export_labels(layout, args.manifest, recordings)
    print(f'labels: {len(labels.written)} written, {len(labels.skipped)} already there')
    if not args.labels_only:
        for name in args.producers.split(','):
            producer = build_producer(name, args, layout)
            report = exporter.export_producer(layout, args.manifest, producer, recordings)
            print(
                f'{name}: {len(report.written)} files written, {len(report.skipped)} already there'
            )
    new = sorted(store.disk_digests(layout).keys() - store.read_manifest(args.manifest).keys())
    print(f'{len(new)} unpinned files; pin them with: bank.py verify --write-manifest')
    return 0


def cmd_recordings(args: argparse.Namespace) -> int:
    """Tab-separated recordings of a set, for the engine example and the shell driver."""
    for rec in _recordings(args):
        print(
            '\t'.join(
                [rec.dataset, rec.recording_id, rec.split, str(rec.audio_path), rec.audio_sha256]
            )
        )
    return 0


def cmd_ls(args: argparse.Namespace) -> int:
    """List the stored key sets and label files."""
    layout = _layout(args)
    for path in sorted((layout.root / 'sets').glob('*/KEY.json')):
        ident = json.loads(path.read_text(encoding='utf-8'))['identity']
        files = len(list(path.parent.rglob('*.safetensors')))
        print(f'{path.parent.name}  {ident["producer"]:14} {ident["kind"]:8} {files} recordings')
    labels = len(list((layout.root / 'labels').rglob('*.labels.jsonl')))
    print(f'labels: {labels} recordings')
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser with one subcommand per bank operation."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument(
        '--root', type=Path, help='bank root (default: <main checkout>/benchmark/speaker_bank)'
    )
    ap.add_argument('--manifest', type=Path, default=store.DEFAULT_MANIFEST)
    ap.add_argument('--keys', type=Path, default=store.DEFAULT_KEYS)
    ap.add_argument('--sets', type=Path, default=catalog.DEFAULT_SETS)
    sub = ap.add_subparsers(dest='cmd')

    ver = sub.add_parser('verify', help='compare the bank with the committed manifest (default)')
    ver.add_argument('--key', action='append', help='check only this key set (repeatable)')
    ver.add_argument('--labels', action='store_true', help='with --key: also check labels/')
    ver.add_argument('--write-manifest', action='store_true', help='pin files that are new')
    ver.set_defaults(func=cmd_verify)

    plan = sub.add_parser('plan', help='list the (recording, key) pairs export would compute')
    plan.add_argument('--set', default='small')
    plan.add_argument('--producers')
    plan.set_defaults(func=cmd_plan)

    exp = sub.add_parser('export', help='compute only the missing keys')
    exp.add_argument('--set', default='small')
    exp.add_argument('--producers', default='reference', help=f'comma list of {PRODUCER_NAMES}')
    exp.add_argument('--labels-only', action='store_true')
    exp.add_argument(
        '--device',
        default='cpu',
        help="cpu or cuda: the pyannote producers' device, rust-embed's engine device (checked)",
    )
    exp.add_argument('--sidecar-url', help='v0.7.0 diar-native sidecar (v070-native)')
    exp.add_argument(
        '--native-models-dir', type=Path, help='the sidecar /models export (its *.onnx are hashed)'
    )
    exp.add_argument(
        '--segmentation',
        default='reference-rttm',
        help='rust-embed: reference-rttm, system:<chunk key_id> or vendor-sim:<recipe slug>',
    )
    exp.add_argument(
        '--vendor-items-dir',
        type=Path,
        help='rust-embed vendor-sim: the vendor_sim/timeline.py items tree (<slug>/<recording>.items.json)',
    )
    exp.add_argument(
        '--embed-models-dir', type=Path, help='rust-embed: the engine wespeaker*.safetensors'
    )
    exp.add_argument(
        '--embed-bucket', help='rust-embed: bucket holding each recording as a stored object'
    )
    exp.add_argument(
        '--embed-revision', help="rust-embed: the Embed reply's model revision (checked per call)"
    )
    exp.add_argument(
        '--embed-math',
        choices=('fp32', 'tf32'),
        help="rust-embed: the engine's embedding math (the reply's, checked per call)",
    )
    exp.add_argument('--embed-key-template', default='speaker-bank/{dataset}/{recording_id}.wav')
    exp.set_defaults(func=cmd_export)

    rec = sub.add_parser('recordings', help='print dataset, id, split, audio path, sha256 (TSV)')
    rec.add_argument('--set', default='small')
    rec.set_defaults(func=cmd_recordings)

    lst = sub.add_parser('ls', help='list the key sets on disk')
    lst.set_defaults(func=cmd_ls)
    return ap


def main(argv: list[str] | None = None) -> int:
    """Dispatch the chosen subcommand; verify by default. Returns the exit code."""
    ap = build_parser()
    args = ap.parse_args(argv)
    if args.cmd is None:
        args = ap.parse_args([*(argv or sys.argv[1:]), 'verify'])
    try:
        return int(args.func(args))
    except BankError as exc:
        print(f'bank: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
