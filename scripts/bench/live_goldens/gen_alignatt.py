#!/usr/bin/env python3
r"""Write the P8 golden: ufal/SimulStreaming's AlignAtt over a real recording, per chunk.

The reference (``simulstreaming_whisper.py`` and its ``simulstreaming`` package at the commit
pinned in ``refs.toml``) runs unmodified as its own command line, in its computationally unaware
simulation (``--comp_unaware``): the recording is fed in chunks of ``--min-chunk-size`` seconds
and every chunk's update runs to completion before the next, so its output does not depend on
how fast the card is. The settings are the engine's live AlignAtt: greedy (``--beams 1``),
``--frame_threshold 25``, ``--audio_max_len 30``, one-second chunks, a fixed language, no voice
activity controller (the recording is one utterance) and no end-of-word model.

The reference prints one JSON line per chunk that emitted text, stamped with the chunk's end
(``emission_time``), and a last line for ``finish()``. The golden keeps, per line, that end, the
tokens and the text: a port fed the same chunks must emit exactly those tokens at exactly those
chunks (plan the live transcription prior-art notes section 3, row P8).

It needs what the reference imports (torch, librosa, tiktoken, its ``whisper`` package's
dependencies), the openai-whisper checkpoint of the model the engine serves
(``large-v3-turbo.pt``) and a card: it is a wave run, not a lane run. The recording must be one of
the licence-cleared files (``docs/whitepaper/datasets.md``); its sha256 and the checkpoint's are
in the golden's header.

    python scripts/bench/live_goldens/gen_alignatt.py --model <large-v3-turbo.pt> --audio <16 kHz wav> \
        [--seconds 30] [--language en]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from typing import Any, cast

import golden_io
import refs

OUT = refs.REPO / 'engine' / 'crates' / 'ot-engine-asr' / 'tests' / 'fixtures' / 'alignatt'
REF_ID = 'simulstreaming'
ENTRY = 'simulstreaming_whisper.py'
RATE = 16000
SETTINGS = {
    'min_chunk_size': 1.0,
    'beams': 1,
    'frame_threshold': 25,
    'audio_max_len': 30.0,
    'audio_min_len': 0.0,
}
COMMAND = (
    'python scripts/bench/live_goldens/gen_alignatt.py --model <large-v3-turbo.pt> --audio <wav>'
)


def clip(audio: Path, seconds: float, out: Path) -> int:
    """Writes the first ``seconds`` of the 16 kHz mono ``audio`` to ``out``; returns its samples."""
    with wave.open(str(audio), 'rb') as src:
        if (src.getframerate(), src.getnchannels(), src.getsampwidth()) != (RATE, 1, 2):
            raise SystemExit(f'{audio}: needs 16 kHz mono 16-bit PCM')
        frames = src.readframes(int(seconds * RATE))
    with wave.open(str(out), 'wb') as dst:
        dst.setnchannels(1)
        dst.setsampwidth(2)
        dst.setframerate(RATE)
        dst.writeframes(frames)
    return len(frames) // 2


def simulate(root: Path, model: Path, wav: Path, language: str) -> list[dict[str, Any]]:
    """Runs the reference's simulation; returns its JSON lines."""
    cmd = [
        sys.executable,
        str(root / ENTRY),
        str(wav),
        '--comp_unaware',
        '--min-chunk-size',
        str(SETTINGS['min_chunk_size']),
        '--lan',
        language,
        '--model_path',
        str(model),
        '--beams',
        str(SETTINGS['beams']),
        '--frame_threshold',
        str(SETTINGS['frame_threshold']),
        '--audio_max_len',
        str(SETTINGS['audio_max_len']),
        '--audio_min_len',
        str(SETTINGS['audio_min_len']),
    ]
    done = subprocess.run(cmd, cwd=root, capture_output=True, text=True, check=True)
    return [json.loads(line) for line in done.stdout.splitlines() if line.startswith('{')]


def build(args: argparse.Namespace) -> dict[str, dict[str, Any]]:
    """Runs the reference on the clip and returns the golden."""
    root = refs.reference_root(REF_ID, args.refs_dir)
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / 'clip.wav'
        samples = clip(args.audio, args.seconds, wav)
        lines = simulate(root, args.model, wav, args.language)
        clip_sha = refs.sha256_file(wav)
    header = refs.provenance(
        [REF_ID],
        Path(__file__).resolve(),
        COMMAND,
        seeds={},
        inputs=[args.audio],
    )
    updates = [
        {
            'end_s': line['emission_time'],
            'tokens': line['tokens'],
            'text': line['text'],
        }
        for line in lines
    ]
    return {
        'alignatt.json': {
            'header': header,
            'model': {'checkpoint': args.model.name, 'sha256': refs.sha256_file(args.model)},
            'settings': {**SETTINGS, 'language': args.language},
            'clip': {'seconds': args.seconds, 'samples': samples, 'sha256': clip_sha},
            'updates': updates,
        }
    }


def main(argv: list[str] | None = None) -> int:
    """Writes (or with ``--check`` compares) the golden."""
    ap = golden_io.parser(__doc__ or '', OUT)
    ap.add_argument('--model', type=Path, required=True, help='the openai-whisper checkpoint')
    ap.add_argument('--audio', type=Path, required=True, help='a 16 kHz mono 16-bit wav')
    ap.add_argument('--seconds', type=float, default=30.0, help='length of the clip used')
    ap.add_argument('--language', default='en')
    args = ap.parse_args(argv)
    try:
        docs = build(args)
    except refs.RefError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    return cast(int, golden_io.finish(docs, args.out, args.check, COMMAND))


if __name__ == '__main__':
    sys.exit(main())
