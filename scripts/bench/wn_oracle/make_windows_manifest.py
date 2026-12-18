#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.12.*"
# dependencies = [
#   "av==18.1.1",
#   "faster-whisper==1.2.1",
#   "numpy==2.4.6",
#   "onnxruntime==1.32.0",
# ]
# ///
r"""Build ``docs/results/benchmark-corpus/wn_oracle_windows.json``: the O20 and O200 window sets (WN 3.1).

    uv run scripts/bench/wn_oracle/make_windows_manifest.py \
        --datasets /mnt/nas/datasets/speech \
        --karpathy <main checkout>/backend/tests/eval/diarization_boundary_corpus/karpathy/karpathy_kwSVtQ7dziU \
        --out docs/results/benchmark-corpus/wn_oracle_windows.json [--lid-clips DIR]

CPU only (Silero VAD through onnxruntime). The datasets and the Karpathy files are read, never
copied or committed; the manifest holds sample ranges and sha256 values only. Composition:

- **O20**: 5 evenly spaced VAD windows from each of four AMI dev meetings, plus `clip30.wav` as
  one whole window (no VAD), as the S11 spike's stage-parity set.
- **O200**: O20, plus 25 more evenly spaced windows per AMI dev meeting, plus every window of
  `karpathy_10m.wav`, plus 40 windows of the multilingual language-ID clips when ``--lid-clips``
  is given (otherwise the ``lid`` list is empty and ``pending`` says why).

Karpathy is acceptance data: it appears here only as oracle input, never as a tuning set.
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path

from wn_common import dump_json, sha256_file
from wn_windows import SR, decode_and_window, pick_evenly

AMI_DEV = ('ES2011a', 'IB4001', 'IS1008a', 'TS3004a')  # one meeting per AMI series
O20_PER_MEETING = 5
O200_EXTRA_PER_MEETING = 25
LID_WINDOWS = 40
CLIP30_SAMPLES = 30 * SR


def entry(source: str, index: int | None, ranges: list[list[int]]) -> dict:
    """Return one manifest entry for a window (or a whole source) with its sample ranges."""
    return {
        'source': source,
        'window': index,
        'ranges': ranges,
        'samples': sum(b - a for a, b in ranges),
    }


def ami_sources(datasets: Path) -> dict[str, Path]:
    """Return the audio path of each AMI dev meeting, checking they are in the dev split."""
    with (datasets / 'MANIFEST.tsv').open(encoding='utf-8', newline='') as fh:
        rows = {
            r['meeting_id']: r for r in csv.DictReader(fh, delimiter='\t') if r['dataset'] == 'ami'
        }
    for meeting in AMI_DEV:
        if rows[meeting]['split'] != 'dev':
            raise SystemExit(f'{meeting} is not in the AMI dev split')
    return {m: datasets / rows[m]['audio_path'] for m in AMI_DEV}


def source_record(path: Path, root: str, base: Path, windowed: dict | None) -> dict:
    """Return the manifest record of a source audio file, with its hash and decoded size."""
    return {
        'root': root,
        'audio': path.relative_to(base).as_posix(),
        'audio_sha256': sha256_file(path),
        'decoded_samples': None if windowed is None else int(windowed['audio'].shape[0]),
        'n_windows': None if windowed is None else len(windowed['ranges']),
    }


def main() -> None:
    """Write the windows manifest for the oracle sources."""
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        '--datasets',
        type=Path,
        required=True,
        help='AMI/ICSI root holding MANIFEST.tsv (read-only)',
    )
    ap.add_argument(
        '--karpathy', type=Path, required=True, help='the Karpathy directory (read-only)'
    )
    ap.add_argument('--lid-clips', type=Path, help='language-ID clips: <dir>/<lang>/*.wav')
    ap.add_argument('--out', type=Path, required=True)
    args = ap.parse_args()

    sources: dict[str, dict] = {}
    o20: list[dict] = []
    o200_extra: list[dict] = []
    vad_options: dict | None = None

    for meeting, path in ami_sources(args.datasets).items():
        windowed = decode_and_window(path)
        vad_options = windowed['options']
        sources[meeting] = {
            'corpus': 'ami',
            'split': 'dev',
            **source_record(path, 'datasets', args.datasets, windowed),
        }
        first = pick_evenly(len(windowed['ranges']), O20_PER_MEETING)
        more = pick_evenly(len(windowed['ranges']), O200_EXTRA_PER_MEETING, frozenset(first))
        o20 += [entry(meeting, i, windowed['ranges'][i]) for i in first]
        o200_extra += [entry(meeting, i, windowed['ranges'][i]) for i in more]

    clip30 = args.karpathy / 'clip30.wav'
    sources['clip30'] = {
        'corpus': 'karpathy',
        **source_record(clip30, 'karpathy', args.karpathy, None),
        'decoded_samples': CLIP30_SAMPLES,
        'n_windows': 1,
    }
    o20.append(entry('clip30', None, [[0, CLIP30_SAMPLES]]))

    ten = args.karpathy / 'karpathy_10m.wav'
    windowed = decode_and_window(ten)
    sources['karpathy_10m'] = {
        'corpus': 'karpathy',
        **source_record(ten, 'karpathy', args.karpathy, windowed),
    }
    o200_extra += [entry('karpathy_10m', i, r) for i, r in enumerate(windowed['ranges'])]

    lid: list[dict] = []
    pending = []
    if args.lid_clips is None:
        pending.append(
            'lid: the multilingual clip set was not supplied (--lid-clips); the 40 LID windows are added when that set exists'
        )
    else:
        clips = sorted(args.lid_clips.glob('*/*.wav'))
        for i in pick_evenly(len(clips), LID_WINDOWS):
            clip = clips[i]
            name = f'lid_{clip.parent.name}_{clip.stem}'
            record = decode_and_window(clip)
            sources[name] = {
                'corpus': 'lid',
                'language': clip.parent.name,
                **source_record(clip, 'lid_clips', args.lid_clips, record),
            }
            lid.append(entry(name, None, [[0, int(record['audio'].shape[0])]]))

    dump_json(
        args.out,
        {
            'schema': 'ot-wn-oracle-windows/v1',
            'note': 'Sample ranges are into the 16 kHz decode of each source (faster-whisper decode_audio). Sources are read-only datasets, never committed. Karpathy is acceptance-only.',
            'faster_whisper': '1.2.1',
            'vad': vad_options,
            'sources': sources,
            'sets': {'O20': o20, 'O200': o20 + o200_extra + lid},
            'pending': pending,
        },
    )
    print(
        f'O20 {len(o20)} windows, O200 {len(o20) + len(o200_extra) + len(lid)} windows -> {args.out}'
    )


if __name__ == '__main__':
    main()
