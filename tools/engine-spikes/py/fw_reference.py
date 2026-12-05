"""faster-whisper 1.2.1 reference hypotheses for S3, run inside the existing GPU worker image
(never installed on the host).

    CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 python3 fw_reference.py --model-dir /models/faster-whisper-large-v3-turbo \\
        --model-label turbo --compute-type int8_float16 --corpus parity_ami_test16.json \\
        --audio-dir /mnt/nas/datasets/speech --out-dir OUT --result OUT/S3-fw.json

Settings match the product's plain path: beam 5, word timestamps, no VAD, no conditioning on
previous text. Output is `ot-parity-hyp/v1` per recording plus an `ot-spike-result/v1`.
"""

from __future__ import annotations

import argparse
import hashlib
import time
from pathlib import Path
from typing import Any

import spike_io


def words_from_segments(segments: Any) -> list[dict[str, Any]]:
    """Flatten faster-whisper segments into hypothesis words (`w`, `start`, `end`, `p`)."""
    words = []
    for segment in segments:
        for word in segment.words or []:
            text = word.word.strip()
            if text:
                words.append(
                    {
                        'w': text,
                        'start': float(word.start),
                        'end': float(word.end),
                        'speaker': None,
                        'p': float(word.probability),
                    }
                )
    return words


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model-dir', required=True)
    parser.add_argument('--model-label', required=True)
    parser.add_argument('--device', default='cuda', choices=['cuda', 'cpu'])
    parser.add_argument('--compute-type', default='int8_float16')
    parser.add_argument('--language', default='en')
    parser.add_argument('--corpus', type=Path)
    parser.add_argument('--audio-dir', type=Path)
    parser.add_argument('--files', type=Path, nargs='*', default=[])
    parser.add_argument('--out-dir', type=Path, required=True)
    parser.add_argument('--result', type=Path, required=True)
    args = parser.parse_args()
    if args.device == 'cuda':
        spike_io.guard_gpu()

    from faster_whisper import WhisperModel, __version__  # imported late: image-only dependency

    if args.corpus:
        inputs = spike_io.load_manifest(args.corpus, args.audio_dir)
    else:
        inputs = [(p.name.split('.')[0], p) for p in args.files]
    model = WhisperModel(args.model_dir, device=args.device, compute_type=args.compute_type)
    system = f'fw-{args.model_label}'
    rows = []
    for recording_id, path in inputs:
        started = time.perf_counter()
        segments, info = model.transcribe(
            str(path),
            language=args.language,
            beam_size=5,
            word_timestamps=True,
            vad_filter=False,
            condition_on_previous_text=False,
        )
        words = words_from_segments(segments)
        wall = time.perf_counter() - started
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        spike_io.write_hyp(
            args.out_dir,
            recording_id,
            system,
            {'asr_provider': 'faster-whisper', 'asr_model': args.model_label},
            sha,
            info.duration,
            words,
        )
        rows.append(
            {
                'id': recording_id,
                'audio_s': info.duration,
                'wall_s': wall,
                'rtfx': info.duration / wall,
                'words': len(words),
            }
        )
    spike_io.write_result(
        args.result,
        'S3',
        'fw_reference.py',
        vars(args) | {'out_dir': str(args.out_dir)},
        {'files': rows},
        {'faster-whisper': __version__},
    )


if __name__ == '__main__':
    main()
