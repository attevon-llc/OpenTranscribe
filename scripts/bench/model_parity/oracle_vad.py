#!/usr/bin/env python3
"""Silero VAD oracle: faster-whisper 1.2.1's ``SileroVADModel`` and ``get_speech_timestamps`` (v0.7.0's VAD).

    CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 python -I scripts/bench/model_parity/oracle_vad.py [--limit N]

Production policy (``transcription/transcriber.py``): ``VadOptions(threshold, min_silence_duration_ms,
min_speech_duration_ms, speech_pad_ms)`` with the app's defaults (``core/constants/transcription.py``
``DEFAULT_VAD_*``) over the whole 16 kHz recording; the model is the one inside the faster-whisper
wheel (ONNX Runtime on the CPU, one thread). Inputs: the three baseline-3 recordings named by
``b3/*.json`` (Karpathy full, AMI ES2004a, IS1009a). Output ``outputs.json``:
``files: {name: {audio_samples, windows, probs, regions, scan_seconds, us_per_window}}`` where
``probs`` is one value per 512-sample frame of the recording zero-padded as faster-whisper pads it,
and ``regions`` the speech sample ranges. The recordings are read, never copied.
"""

from __future__ import annotations

import sys
import time
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from typing import TYPE_CHECKING

import oracle_common as oc

if TYPE_CHECKING:
    import numpy as np

NAMES = ('karpathy', 'ES2004a', 'IS1009a')
FRAME = 512
# Mirrors the VAD defaults in backend/app/core/constants/transcription.py (threshold, min speech/silence, pad).
OPTIONS = {
    'threshold': 0.5,
    'min_speech_duration_ms': 250,
    'min_silence_duration_ms': 2000,
    'speech_pad_ms': 400,
}


def read_wav(path: Path) -> np.ndarray:
    """A 16 kHz mono 16-bit WAV as float32 in [-1, 1), the samples faster-whisper decodes it to."""
    import numpy as np

    with wave.open(str(path)) as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
            raise SystemExit(f'{path}: need 16 kHz mono 16-bit PCM')
        raw = w.readframes(w.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def main() -> int:
    """Run the VAD oracle over the b3 recordings and write its outputs."""
    parser = oc.base_parser(__doc__ or '')
    args = parser.parse_args()
    listings = {p.stem: p for p in oc.read_inputs('b3/*.json')}
    names = oc.limited([n for n in NAMES if n in listings], args.limit)
    audio_paths = {n: Path(oc.load_json(listings[n])['audio']) for n in names}
    inputs = [listings[n] for n in names] + list(audio_paths.values())

    def compute() -> oc.OracleResult:
        import numpy as np
        from faster_whisper.vad import VadOptions, get_speech_timestamps, get_vad_model

        files = {}
        model = get_vad_model()
        for name in names:
            audio = read_wav(audio_paths[name])
            # faster-whisper pads to a whole frame count, a full zero frame when already whole.
            padded = np.pad(audio, (0, FRAME - audio.shape[0] % FRAME))
            started = time.perf_counter()
            probs = model(padded)
            seconds = time.perf_counter() - started
            regions = get_speech_timestamps(audio, VadOptions(**OPTIONS))
            files[name] = {
                'audio_samples': int(audio.shape[0]),
                'windows': int(probs.shape[0]),
                'scan_seconds': round(seconds, 3),
                'us_per_window': seconds * 1e6 / max(int(probs.shape[0]), 1),
                'probs': [float(p) for p in probs.reshape(-1)],
                'regions': [[int(r['start']), int(r['end'])] for r in regions],
            }
        return {'params': OPTIONS, 'files': files}, None, {}

    oc.run_cached(
        oracle='silero-vad', model_id=None, inputs=inputs, script=__file__, args=args,
        compute=compute,
    )  # fmt: skip # hand-wrapped call kept readable
    return 0


if __name__ == '__main__':
    sys.exit(main())
