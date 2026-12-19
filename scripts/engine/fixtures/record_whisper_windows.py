#!/usr/bin/env python3
r"""Record faster-whisper's Whisper windows for the engine's window planner fixture.

The native Whisper backend plans its windows as faster-whisper 1.2.1's batched pipeline does
(``BatchedInferencePipeline.transcribe``): ``get_speech_timestamps`` with
``max_speech_duration_s = chunk_length`` (30 s), then ``collect_chunks`` packs the speech chunks
into windows of at most 30 s. This script is the oracle for
``engine/crates/ot-engine-asr/src/whisper/plan.rs``: it runs faster-whisper's own two functions on
a speech-probability stream and writes the chunks and each window's source sample ranges.

The stream is built from the real Silero v6 probabilities of the engine's VAD fixture
(``engine/crates/ot-engine-vad/tests/fixtures/silero_v6_sample_short.json``, recorded from
``backend/tests/fixtures/media/sample_short.wav``): copies of it back to back make speech runs
longer than 30 s, so the max-duration split is exercised, and stretches of silence between them
end windows. faster-whisper's VAD model is replaced by one that returns this stream, so only
the rules under test run. CPU only and offline::

    scripts/bench/run-in-v070.sh scripts/engine/fixtures/record_whisper_windows.py \\
        engine/crates/ot-engine-vad/tests/fixtures/silero_v6_sample_short.json \\
        engine/crates/ot-engine-asr/tests/fixtures/whisper_windows.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import faster_whisper
import faster_whisper.vad as fw_vad
import numpy as np

SCHEMA = 'ot-engine-whisper-windows/v1'
FRAME = 512
SR = 16000
CHUNK_LENGTH = 30
# The tail of the last frame: the stream covers (frames - 1) * 512 + TAIL samples.
TAIL = 200

# Each case is the request's VAD options (ms); `neg_threshold` None is faster-whisper's default.
# The first is what the v0.7.0 app sends, the second the batched pipeline's own default.
CASES: list[dict[str, Any]] = [
    {
        'threshold': 0.5,
        'neg_threshold': None,
        'min_speech_ms': 250,
        'min_silence_ms': 2000,
        'speech_pad_ms': 400,
    },
    {
        'threshold': 0.5,
        'neg_threshold': None,
        'min_speech_ms': 0,
        'min_silence_ms': 160,
        'speech_pad_ms': 400,
    },
    {
        'threshold': 0.35,
        'neg_threshold': None,
        'min_speech_ms': 100,
        'min_silence_ms': 500,
        'speech_pad_ms': 200,
    },
    {
        'threshold': 0.6,
        'neg_threshold': 0.3,
        'min_speech_ms': 0,
        'min_silence_ms': 100,
        'speech_pad_ms': 30,
    },
]  # fmt: skip -- hand-aligned layout kept for readability


def quiet(frames: int) -> np.ndarray:
    """``frames`` frames of silence."""
    return np.full(frames, 0.02, dtype=np.float32)


def stream(probs: list[float]) -> np.ndarray:
    """Real probabilities laid out as long speech runs separated by silences."""
    s = np.asarray(probs, dtype=np.float32)
    parts = [s, s, s, s, quiet(100), s, s, quiet(70), s[::-1], s[::-1], s[::-1], quiet(10)]
    parts += [s] * 5
    return np.concatenate(parts)


class StreamModel:
    """Stands in for faster-whisper's ``SileroVADModel``: returns the recorded stream."""

    def __init__(self, probs: np.ndarray) -> None:
        """Hold the recorded per-frame speech probabilities."""
        self.probs = probs

    def __call__(self, audio: np.ndarray) -> np.ndarray:
        """Return the recorded probabilities for `audio`, which must cover exactly those frames."""
        if audio.shape[0] != self.probs.shape[0] * FRAME:
            raise SystemExit(
                f'padded audio of {audio.shape[0]} samples for {self.probs.shape[0]} frames'
            )
        return self.probs


def windows(n_samples: int, chunks: list[dict]) -> list[list[list[int]]]:
    """Source sample ranges of each window ``collect_chunks`` builds (an index signal)."""
    index = np.arange(n_samples, dtype=np.float64)
    audio_chunks, _ = fw_vad.collect_chunks(
        index, chunks, sampling_rate=SR, max_duration=CHUNK_LENGTH
    )
    out = []
    for chunk in audio_chunks:
        ranges: list[list[int]] = []
        for v in chunk.astype(np.int64).tolist():
            if ranges and ranges[-1][1] == v:
                ranges[-1][1] = v + 1
            else:
                ranges.append([v, v + 1])
        out.append(ranges)
    return out


def main() -> int:
    """Record the window fixture named on the command line."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        'vad_fixture', type=Path, help='the engine VAD fixture (real probabilities)'
    )
    parser.add_argument('out', type=Path, help='fixture JSON to write')
    args = parser.parse_args()

    source = json.loads(args.vad_fixture.read_text())
    probs = stream(source['probs'])
    n_samples = (probs.shape[0] - 1) * FRAME + TAIL
    fw_vad.get_vad_model = lambda: StreamModel(probs)
    audio = np.zeros(n_samples, dtype=np.float32)
    cases: list[dict[str, Any]] = []
    for params in CASES:
        options = fw_vad.VadOptions(
            threshold=params['threshold'],
            neg_threshold=params['neg_threshold'],
            min_speech_duration_ms=params['min_speech_ms'],
            min_silence_duration_ms=params['min_silence_ms'],
            speech_pad_ms=params['speech_pad_ms'],
            max_speech_duration_s=CHUNK_LENGTH,
        )
        chunks = fw_vad.get_speech_timestamps(audio, options)
        cases.append(
            {
                'params': params,
                'chunks': [[c['start'], c['end']] for c in chunks],
                'windows': windows(n_samples, chunks) if chunks else [],
            }
        )
    doc = {
        'schema': SCHEMA,
        'source': {'vad_fixture': args.vad_fixture.as_posix(), 'recipe': 'stream() in this script'},
        'oracle': {'faster_whisper': faster_whisper.__version__, 'numpy': np.__version__},
        'audio_samples': n_samples,
        'probs': [float(p) for p in probs],
        'cases': cases,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(doc, indent=1) + '\n', encoding='utf-8')
    print(f'{args.out}: {probs.shape[0]} frames, {[len(c["windows"]) for c in cases]} windows')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
