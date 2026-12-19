#!/usr/bin/env python3
"""Gender oracle: the app's speaker-attribute policy and model on the CPU in FP32.

    CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 python -I scripts/bench/model_parity/oracle_gender.py [--limit N]
        [--set ami-test16,icsi-s8]

The Python gender service this oracle once imported is gone (v0.8.0: the engine classifies), so
the reference is inlined here with its original policy: per speaker ``merge_adjacent_segments``
(gap 0.5 s), ``select_top_segments`` (at most 5, at least ``SPEAKER_SHORT_SEGMENT_MIN_DURATION``),
a 20 s ``center_window``, the ffmpeg fetch (``extract_audio_segment_np`` below), a
``Wav2Vec2FeatureExtractor`` with ``do_normalize`` per clip, and the vote (each clip adds its
winning probability to its label; the confidence is that sum over the clips). A forward hook on the model records each clip's logits, so the per-clip
probabilities (not only the top class) are in the output. The segments are the reference RTTM
speakers of B3 (Karpathy 2, ES2004a 4, IS1009a 4 speakers), or with ``--set`` the reference
speakers of speaker bank recording sets (``docs/results/benchmark-corpus/speaker_bank_sets.json``), with
sex from the pinned ``labels/attributes`` files (SX-1 leg SX-L1). Output ``outputs.json``:
``speakers: [{recording, speaker, sex (AMI participants.xml), windows, clips: [{start, end,
samples, probs}], votes, clip_count, label, confidence}]``.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gender_sets
import oracle_common as oc

if TYPE_CHECKING:
    import numpy as np


def _set_inputs(names: str) -> list[Path]:
    """Input documents of bank recording sets, written under the inputs directory."""
    from gender_head import data
    from speaker_bank import catalog, store

    sets, cat = catalog.load_sets(), catalog.load_catalog()
    recordings = {
        r.key: r for name in names.split(',') for r in catalog.resolve_set(name.strip(), sets, cat)
    }
    bank = data.BankPaths(store.Layout(store.default_root().resolve()))
    out = oc.inputs_dir() / 'gender' / names.replace(',', '+')
    return cast(list[Path], gender_sets.build_inputs(list(recordings.values()), bank, out))


def extract_audio_segment_np(source: str, start: float, duration: float) -> np.ndarray | None:
    """The reference clip fetch: ffmpeg seeks to ``start`` and decodes ``duration`` s as 16 kHz f32 mono.

    The app's own copy of this function went with its last caller (v0.8.0: the engine decodes);
    the oracle keeps it because it IS the reference the engine's clips are compared with.
    Returns a 1-D float32 array, or ``None`` when ffmpeg fails or the window is empty.
    """
    import subprocess

    import numpy as np

    if duration <= 0:
        return None
    cmd = [
        'ffmpeg',
        '-ss',
        str(max(0.0, start)),
        '-i',
        source,
        '-map',
        '0:a:0?',
        '-t',
        str(duration),
        '-vn',
        '-f',
        'f32le',
        '-acodec',
        'pcm_f32le',
        '-ac',
        '1',
        '-ar',
        '16000',
        '-v',
        'quiet',
        '-',
    ]
    proc = subprocess.run(cmd, capture_output=True, timeout=30, check=False)
    if proc.returncode != 0 or not proc.stdout:
        return None
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


def main() -> int:
    """Compute the gender classifier oracle outputs and return the exit status."""
    parser = oc.base_parser(__doc__ or '')
    parser.add_argument('--set', help='comma list of speaker bank recording sets (default: B3)')
    args = parser.parse_args()
    paths = _set_inputs(args.set) if args.set else oc.read_inputs('b3/*.json')

    def compute() -> oc.OracleResult:
        oc.bootstrap_app()
        import torch
        from transformers import Wav2Vec2FeatureExtractor, Wav2Vec2ForSequenceClassification

        from app.core.constants.speakers import SPEAKER_SHORT_SEGMENT_MIN_DURATION
        from app.services.voiceprint_upgrade.audio_segment_utils import (
            merge_adjacent_segments,
            select_top_segments,
        )

        oc.set_threads(args.threads)
        repo = 'prithivMLmods/Common-Voice-Gender-Detection'
        id2label = {0: 'female', 1: 'male'}
        max_clip_seconds = 20.0
        extractor = Wav2Vec2FeatureExtractor.from_pretrained(repo)
        model = Wav2Vec2ForSequenceClassification.from_pretrained(repo).eval()
        logits_seen: list = []
        model.register_forward_hook(lambda _m, _i, out: logits_seen.append(out.logits))
        extracted: dict[tuple[float, float], int] = {}

        def center_window(segment: Any, max_duration: Any) -> dict[str, Any]:
            duration = segment['end'] - segment['start']
            if duration <= max_duration:
                return dict(segment)
            start = segment['start'] + (duration - max_duration) / 2
            return {**segment, 'start': start, 'end': start + max_duration}

        def run_gender_inference(source: Any, items: Any) -> tuple[Any, Any]:
            """The vote over a speaker's clips: ``({speaker: {label: summed prob}}, {speaker: n})``."""
            probs: dict[int, dict[str, float]] = {}
            counts: dict[int, int] = {}
            for speaker_id, window in items:
                duration = window['end'] - window['start']
                audio = extract_audio_segment_np(source, window['start'], duration)
                extracted[(window['start'], duration)] = 0 if audio is None else len(audio)
                if audio is None or len(audio) < 16000:
                    continue
                max_samples = int(max_clip_seconds * 16000)
                if len(audio) > max_samples:
                    start = (len(audio) - max_samples) // 2
                    audio = audio[start : start + max_samples]
                inputs = extractor(audio, sampling_rate=16000, return_tensors='pt', padding=True)
                with torch.inference_mode():
                    logits = model(**inputs).logits
                p = torch.softmax(logits, dim=1).squeeze()
                top = int(p.argmax())
                votes = probs.setdefault(speaker_id, {'male': 0.0, 'female': 0.0})
                votes[id2label[top]] += float(p[top])
                counts[speaker_id] = counts.get(speaker_id, 0) + 1
            return probs, counts

        started = time.perf_counter()
        speakers_out = []
        count = 0
        for path in paths:
            doc = oc.load_json(path)
            names = sorted({s['speaker'] for s in doc['rttm']})
            for speaker_id, name in enumerate(names):
                if args.limit and count >= args.limit:
                    break
                count += 1
                segs = [
                    {'start': s['start'], 'end': s['end']}
                    for s in doc['rttm']
                    if s['speaker'] == name
                ]
                selected = select_top_segments(
                    merge_adjacent_segments(segs),
                    min_duration=SPEAKER_SHORT_SEGMENT_MIN_DURATION,
                    max_segments=5,
                )
                items = [(speaker_id, center_window(seg, max_clip_seconds)) for seg in selected]
                logits_seen.clear()
                probs, clip_counts = run_gender_inference(doc['audio'], items)
                captured = iter(logits_seen)
                clips = []
                for _sid, window in items:
                    duration = window['end'] - window['start']
                    samples = extracted.get((window['start'], duration), 0)
                    if samples < 16000:  # production skips short or failed fetches
                        continue
                    p = torch.softmax(next(captured).squeeze(0), dim=-1).tolist()
                    clips.append(
                        {
                            'start': window['start'],
                            'end': window['end'],
                            'samples': samples,
                            'probs': {id2label[i]: p[i] for i in range(len(p))},
                        }
                    )
                votes = probs.get(speaker_id, {})
                label = max(votes, key=lambda k: votes[k]) if votes else None
                n = clip_counts.get(speaker_id, 0)
                speakers_out.append(
                    {
                        'recording': doc['name'],
                        'speaker': name,
                        'sex': doc['sex'].get(name),
                        'windows': [w for _, w in items],
                        'clips': clips,
                        'votes': votes,
                        'clip_count': n,
                        'label': label,
                        'confidence': (votes[label] / n) if label and n else None,
                    }
                )
        timing = {'seconds_inference': round(time.perf_counter() - started, 3)}
        return {'speakers': speakers_out}, None, {'timings': timing}

    oc.run_cached(
        oracle='gender', model_id='gender', inputs=paths, script=__file__, args=args,
        compute=compute,
    )  # fmt: skip # hand-wrapped call kept readable
    return 0


if __name__ == '__main__':
    sys.exit(main())
