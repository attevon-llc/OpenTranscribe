#!/usr/bin/env python3
r"""SX-2 offline region study and the window files of its decode arms (plan section 3.7, steps 1-2).

    backend/venv/bin/python scripts/bench/vad_source/regions.py study --set b3 --key a0851d95e15795e9 \
        --silero-windows RUN/fw/windows --refs benchmark/parity_refs --out OUT/regions.json
    backend/venv/bin/python scripts/bench/vad_source/regions.py windows --set b3 --key a0851d95e15795e9 \
        --silero-windows RUN/fw/windows --refs benchmark/parity_refs --arms A0,A1/fw --out OUT

``study`` computes, for every arm, the detection miss and false-alarm seconds against the reference
turns, the reference words outside every window (V-4) and the decoded audio, as one
``ot-parity-score/v1`` document per arm. ``windows`` writes, per arm, ``<out>/<arm>/regions.json``
(``ot-speech-regions/v1``, the input of ``oracle_real_faster_whisper.py hyp --speech-regions``)
and ``<out>/<arm>/windows/<recording>/`` in ``ot-wn-file-windows/v1`` for ``ot-whisper-bench``.

``compare`` reads two ``run-baseline3.sh`` directories (an arm and A0) and writes the arm-minus-A0
deltas that ``parity_gate.py --family whisper --key-prefix sx2.`` bounds (plan section 3.8).

The segmentation tensors come from the speaker bank and are verified against its manifest first
(a mismatch or a recording the key set lacks exits 1: nothing is recomputed). No audio is decoded;
the Silero control arms run faster-whisper's CPU Silero over the PCM a window dump already holds.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, cast

if __package__ in (None, ''):  # run as a script: put ``scripts/`` on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from speaker_bank import store
from speaker_bank.errors import BankError

from vad_source import build, compare, inputs, packing, study

EXIT_BANK = 1
REGIONS_SCHEMA = packing.wn_module('wn_regions').SCHEMA


def _write(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def _load(args: argparse.Namespace) -> list[inputs.RecordingInput]:
    return cast(
        list[inputs.RecordingInput],
        inputs.load(
            set_name=args.set,
            key_id=args.key,
            layout=store.Layout((args.root or store.default_root()).resolve()),
            refs=args.refs,
            silero_windows=args.silero_windows,
        ),
    )


def arm_dir_name(arm: str) -> str:
    """``A1/fw`` -> ``A1-fw``; ``A0'`` -> ``A0p`` (a directory name)."""
    return arm.replace("'", 'p').replace('/', '-')


def vad_doc(arm: str) -> dict[str, Any]:
    """The ``vad`` block of a window file: the options the arm's regions were made with."""
    if arm in study.CONTROLS:
        return {'source': 'silero', 'arm': arm, **study.CONTROLS[arm]}
    options = vars(build.vad_options(build.arm_named(arm)))
    limit = options['max_speech_duration_s']
    options['max_speech_duration_s'] = None if limit == build.NO_LIMIT_S else limit
    return {'source': 'segmentation', 'arm': arm, **options}


def write_arm(rec: inputs.RecordingInput, arm: str, out: Path) -> int:
    """Write one arm's regions and windows for one recording; returns its window count."""
    chunks = study.chunks_for(rec, arm)
    ranges, meta = packing.windows_of(rec.n_samples, chunks)
    t = rec.template
    doc = packing.wn_module('wn_hyp_files').file_windows_doc(
        recording_id=rec.recording_id,
        audio_sha256=rec.audio_sha256,
        samples=rec.n_samples,
        prompt=t['prompt'],
        suppress_tokens=t['suppress_tokens'],
        vad=vad_doc(arm),
        meta=meta,
        ranges=ranges,
        model=t['model'],
        language=t['language'],
    )
    target = out / arm_dir_name(arm) / 'windows' / rec.recording_id
    _write(target / inputs.WINDOWS_FILE, doc)
    pcm = target / inputs.PCM_FILE
    pcm.unlink(missing_ok=True)
    pcm.symlink_to((rec.dump_dir / inputs.PCM_FILE).resolve())
    regions_path = out / arm_dir_name(arm) / 'regions.json'
    regions = json.loads(regions_path.read_text()) if regions_path.is_file() else {}
    regions.update({'schema': REGIONS_SCHEMA, 'arm': arm, 'vad': vad_doc(arm)})
    regions.setdefault('recordings', {})[rec.recording_id] = {
        'audio_sha256': rec.audio_sha256,
        'samples': rec.n_samples,
        'chunks': [{'start': int(c['start']), 'end': int(c['end'])} for c in chunks],
    }
    _write(regions_path, regions)
    return len(meta)


def cmd_study(args: argparse.Namespace) -> int:
    """Run the region study and write its JSON document."""
    doc = study.run(_load(args), controls=not args.no_controls)
    doc['bank_key'] = args.key
    doc['set'] = args.set
    _write(args.out, doc)
    print(args.out)
    return 0


def cmd_windows(args: argparse.Namespace) -> int:
    """Write the window files of the requested decode arms."""
    known = study.arm_names()
    arms = [a for a in args.arms.split(',') if a]
    unknown = [a for a in arms if a not in known]
    if unknown:
        print(f'unknown arms {unknown}; known: {known}', file=sys.stderr)
        return 2
    for rec in _load(args):
        for arm in arms:
            count = write_arm(rec, arm, args.out)
            print(f'{arm} {rec.recording_id}: {count} windows', file=sys.stderr)
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    """Compare a decode run against a base run and write the result."""
    turns = compare.load_turns(args.turns_from) if args.turns_from else None
    arm = compare.read_run(args.run, args.side, args.refs, turns)
    base = compare.read_run(args.base, args.side, args.refs, turns)
    doc = compare.compare(arm, base, args.run.name, args.base.name)
    _write(args.out, doc)
    print(args.out)
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the command line parser with its study, windows and compare subcommands."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument('--set', default='b3', help='named recording set of the speaker bank')
        p.add_argument('--key', required=True, help='chunk key_id holding segmentation_u8')
        p.add_argument('--root', type=Path, help='bank root (default: main checkout benchmark/)')
        p.add_argument('--silero-windows', type=Path, required=True, help='RUN/fw/windows dump')
        p.add_argument('--refs', type=Path, required=True, help='ot-parity-ref/v1 tree')

    st = sub.add_parser('study', help='score every arm offline')
    common(st)
    st.add_argument('--out', type=Path, required=True, help='regions.json to write')
    st.add_argument('--no-controls', action='store_true', help='skip the CPU Silero control arms')
    st.set_defaults(func=cmd_study)

    wi = sub.add_parser('windows', help='write regions and window files for decode arms')
    common(wi)
    wi.add_argument('--arms', required=True, help='comma list, e.g. A0,A1/fw (see study output)')
    wi.add_argument('--out', type=Path, required=True, help='directory of arm directories')
    wi.set_defaults(func=cmd_windows)

    co = sub.add_parser('compare', help='an arm run minus the A0 run, for the sx2.* gate rows')
    co.add_argument('--run', type=Path, required=True, help='run-baseline3.sh directory of the arm')
    co.add_argument('--base', type=Path, required=True, help='the A0 run directory, same leg')
    co.add_argument('--refs', type=Path, required=True, help='ot-parity-ref/v1 tree')
    co.add_argument(
        '--turns-from',
        type=Path,
        help='ot-parity-hyp/v1 directory whose turns label both runs (V-6); without it V-6 is omitted',
    )
    co.add_argument('--side', choices=('fw', 'native'), default='native')
    co.add_argument('--out', type=Path, required=True, help='ot-parity-score/v1 file to write')
    co.set_defaults(func=cmd_compare)
    return ap


def main(argv: list[str] | None = None) -> int:
    """Run the command line, mapping bank errors to their exit code."""
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except BankError as exc:
        print(f'regions.py: {exc}', file=sys.stderr)
        return EXIT_BANK


if __name__ == '__main__':
    sys.exit(main())
