#!/usr/bin/env python3
"""faster-whisper's own VAD windows and baseline, so both engines decode identical windows.

    # CPU: decode, Silero VAD and window assembly exactly as BatchedInferencePipeline does
    python fw_windows.py dump AUDIO --out DIR [--vad-json '{"threshold": 0.5}']

    # GPU (M0-N only, CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1): the faster-whisper baseline on those windows
    python fw_windows.py baseline DIR --model PATH_OR_ID [--batch-size 8] [--language en]

`dump` writes DIR/audio.f32 (16 kHz mono float32, little-endian: the exact samples faster-whisper
decodes) and DIR/windows.json:

    {"source": AUDIO, "samples": N, "sample_rate": 16000, "vad": {...VadOptions},
     "speech_chunks": [{"start": s, "end": e}, ...],          # get_speech_timestamps, samples
     "windows": [{"offset": s, "duration": s, "ranges": [[a, b], ...]}, ...]}

A window's audio is the concatenation of `audio[a:b]` over its ranges. The ranges are read off
`collect_chunks` applied to the sample indices themselves, so they reproduce its output exactly,
including its handling of the first segment of a new window. The Rust side is
`src/windows.rs`.

`baseline` runs faster-whisper 1.2.1 `BatchedInferencePipeline.transcribe` with the S11 settings
(survey §8: FP16, `beam_size=1`, `without_timestamps=True`, `word_timestamps=True`) on the same
audio, and writes DIR/baseline.<model>.json with segments, words, tokens, wall time and the
faster-whisper / CTranslate2 versions. It asserts that its windows equal the dumped ones.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
from faster_whisper.audio import decode_audio
from faster_whisper.vad import VadOptions, collect_chunks, get_speech_timestamps

SR = 16000
CHUNK_LENGTH = 30


def vad_options(override: dict) -> VadOptions:
    """The batched pipeline's default VAD options (`transcribe.py`), plus overrides."""
    opts = {'max_speech_duration_s': CHUNK_LENGTH, 'min_silence_duration_ms': 160, **override}
    return VadOptions(**opts)


def window_ranges(n: int, speech: list[dict]) -> tuple[list[list[list[int]]], list[dict]]:
    """Source sample ranges of each window collect_chunks builds over n samples."""
    index = np.arange(n, dtype=np.float64)
    chunks, meta = collect_chunks(index, speech, sampling_rate=SR, max_duration=CHUNK_LENGTH)
    out = []
    for c in chunks:
        idx = c.astype(np.int64)
        ranges: list[list[int]] = []
        for v in idx.tolist():
            if ranges and ranges[-1][1] == v:
                ranges[-1][1] = v + 1
            else:
                ranges.append([v, v + 1])
        out.append(ranges)
    return out, meta


def dump(a: argparse.Namespace) -> None:
    audio = decode_audio(str(a.audio), sampling_rate=SR)
    opts = vad_options(json.loads(a.vad_json))
    speech = get_speech_timestamps(audio, opts)
    ranges, meta = window_ranges(audio.shape[0], speech)
    a.out.mkdir(parents=True, exist_ok=True)
    audio.astype('<f4').tofile(a.out / 'audio.f32')
    doc = {
        'source': str(a.audio),
        'samples': int(audio.shape[0]),
        'sample_rate': SR,
        'vad': vars(opts),
        'speech_chunks': [{'start': int(c['start']), 'end': int(c['end'])} for c in speech],
        'windows': [
            {'offset': float(m['offset']), 'duration': float(m['duration']), 'ranges': r}
            for m, r in zip(meta, ranges, strict=True)
        ],
    }
    (a.out / 'windows.json').write_text(json.dumps(doc) + '\n')
    print(f'{len(ranges)} windows, {len(speech)} speech chunks -> {a.out}')


def baseline(a: argparse.Namespace) -> None:
    import ctranslate2
    import faster_whisper
    from faster_whisper import BatchedInferencePipeline, WhisperModel

    doc = json.loads((a.dir / 'windows.json').read_text())
    audio = np.fromfile(a.dir / 'audio.f32', dtype='<f4')
    speech = get_speech_timestamps(audio, VadOptions(**doc['vad']))
    ranges, _ = window_ranges(audio.shape[0], speech)
    if ranges != [w['ranges'] for w in doc['windows']]:
        raise SystemExit('faster-whisper builds different windows from the dumped ones')
    model = WhisperModel(a.model, device='cuda', compute_type='float16')
    pipe = BatchedInferencePipeline(model)
    t0 = time.perf_counter()
    segments, info = pipe.transcribe(
        audio,
        language=a.language,
        batch_size=a.batch_size,
        beam_size=1,
        without_timestamps=True,
        word_timestamps=True,
        vad_parameters=doc['vad'],
    )
    segs = list(segments)
    wall = time.perf_counter() - t0
    out = {
        'model': a.model,
        'batch_size': a.batch_size,
        'language': info.language,
        'faster_whisper': faster_whisper.__version__,
        'ctranslate2': ctranslate2.__version__,
        'wall_s': wall,
        'audio_s': audio.shape[0] / SR,
        'segments': [
            {
                'start': s.start,
                'end': s.end,
                'text': s.text,
                'tokens': s.tokens,
                'no_speech_prob': s.no_speech_prob,
                'avg_logprob': s.avg_logprob,
                'words': [
                    {'word': w.word, 'start': w.start, 'end': w.end, 'probability': w.probability}
                    for w in (s.words or [])
                ],
            }
            for s in segs
        ],
    }
    name = Path(a.model).name.replace('/', '_')
    (a.dir / f'baseline.{name}.json').write_text(json.dumps(out) + '\n')
    print(f'{len(segs)} segments, {out["audio_s"] / wall:.1f}x real time -> {a.dir}')


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest='cmd', required=True)
    d = sub.add_parser('dump', help='decode, VAD and windows (CPU)')
    d.add_argument('audio', type=Path)
    d.add_argument('--out', type=Path, required=True)
    d.add_argument('--vad-json', default='{}', help='VadOptions overrides as JSON')
    b = sub.add_parser('baseline', help='faster-whisper on the dumped windows (GPU)')
    b.add_argument('dir', type=Path)
    b.add_argument('--model', required=True, help='CT2 model directory or HF id')
    b.add_argument('--batch-size', type=int, default=8)
    b.add_argument('--language', default='en')
    a = ap.parse_args()
    {'dump': dump, 'baseline': baseline}[a.cmd](a)


if __name__ == '__main__':
    main()
