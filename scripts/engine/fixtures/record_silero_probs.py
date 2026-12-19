#!/usr/bin/env python3
r"""Record faster-whisper's Silero v6 probabilities and speech regions for an engine VAD fixture.

The engine's VAD (``engine/crates/ot-engine-vad``) must give the probabilities faster-whisper
1.2.1 gives on the same audio, and its ``regions()`` must equal faster-whisper's
``get_speech_timestamps`` (without the ``max_speech_duration_s`` split). This script is the
oracle: it runs faster-whisper's own ``SileroVADModel`` and ``get_speech_timestamps`` on a short
16 kHz mono WAV and writes what they return.

CPU only and offline, so recording a fixture never touches a GPU or the network: run it in the
pinned v0.7.0 image (scripts/bench/run-in-v070.sh hides CUDA and the network); the model is the one inside
the faster-whisper wheel, so nothing is downloaded::

    CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 scripts/bench/run-in-v070.sh \
        scripts/engine/fixtures/record_silero_probs.py \
        backend/tests/fixtures/media/sample_short.wav \
        engine/crates/ot-engine-vad/tests/fixtures/silero_v6_sample_short.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import wave
from pathlib import Path
from typing import Any

import faster_whisper
import numpy as np
from faster_whisper.utils import get_assets_path
from faster_whisper.vad import VadOptions, get_speech_timestamps, get_vad_model

SCHEMA = 'ot-engine-vad-fixture/v1'
FRAME = 512
MAX_SECONDS = 30.0

# Each case is a RegionParams of the engine (min_* and pad in ms). `neg_threshold` None means
# faster-whisper's default, max(threshold - 0.15, 0.01).
CASES: list[dict[str, Any]] = [
    {
        'threshold': 0.5,
        'neg_threshold': None,
        'min_speech_ms': 0,
        'min_silence_ms': 2000,
        'speech_pad_ms': 400,
    },
    {
        'threshold': 0.5,
        'neg_threshold': None,
        'min_speech_ms': 250,
        'min_silence_ms': 160,
        'speech_pad_ms': 30,
    },
    {
        'threshold': 0.7,
        'neg_threshold': 0.2,
        'min_speech_ms': 100,
        'min_silence_ms': 100,
        'speech_pad_ms': 0,
    },
]


def read_wav(path: Path) -> np.ndarray:
    """Read a 16 kHz mono 16-bit WAV of at most 30 s as float32 in [-1, 1)."""
    with wave.open(str(path)) as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
            raise SystemExit(f'{path}: need 16 kHz mono 16-bit PCM')
        if w.getnframes() > MAX_SECONDS * 16000:
            raise SystemExit(f'{path}: longer than {MAX_SECONDS} s')
        raw = w.readframes(w.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def main() -> int:
    """Record Silero VAD speech probabilities for the reference audio as a golden fixture."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('wav', type=Path, help='16 kHz mono 16-bit WAV, at most 30 s')
    parser.add_argument('out', type=Path, help='fixture JSON to write')
    args = parser.parse_args()

    audio = read_wav(args.wav)
    # faster-whisper pads to a whole frame count, adding a full zero frame when already whole.
    padded = np.pad(audio, (0, FRAME - audio.shape[0] % FRAME))
    probs = get_vad_model()(padded)
    model_path = Path(get_assets_path()) / 'silero_vad_v6.onnx'

    cases: list[dict[str, Any]] = []
    for params in CASES:
        options = VadOptions(
            threshold=params['threshold'],
            neg_threshold=params['neg_threshold'],
            min_speech_duration_ms=params['min_speech_ms'],
            min_silence_duration_ms=params['min_silence_ms'],
            speech_pad_ms=params['speech_pad_ms'],
        )
        regions = get_speech_timestamps(audio, options)
        cases.append({'params': params, 'regions': [[r['start'], r['end']] for r in regions]})

    doc: dict[str, Any] = {
        'schema': SCHEMA,
        'source': {
            'wav': args.wav.as_posix(),
            'sha256': hashlib.sha256(args.wav.read_bytes()).hexdigest(),
        },
        'oracle': {
            'faster_whisper': faster_whisper.__version__,
            'model': 'faster_whisper/assets/silero_vad_v6.onnx',
            'model_sha256': hashlib.sha256(model_path.read_bytes()).hexdigest(),
        },
        'audio_samples': int(audio.shape[0]),
        'probs': [float(p) for p in np.asarray(probs, dtype=np.float32).reshape(-1)],
        'cases': cases,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(doc, indent=1) + '\n', encoding='utf-8')
    print(f'{args.out}: {len(doc["probs"])} frames, {len(cases)} cases')
    return 0


if __name__ == '__main__':
    sys.exit(main())
