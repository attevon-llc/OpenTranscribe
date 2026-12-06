#!/usr/bin/env python3
"""Gender oracle: the app's speaker-attribute policy and model on the CPU in FP32.

    CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 python -I scripts/model_parity/oracle_gender.py [--limit N]

Reuses the production code unchanged: per speaker ``merge_adjacent_segments`` (gap 0.5 s),
``select_top_segments`` (at most 5, at least ``SPEAKER_SHORT_SEGMENT_MIN_DURATION``),
``center_window`` (20 s), the ffmpeg fetch and the vote of
``tasks/speaker_attribute_inference._run_gender_inference_parallel``, and
``SpeakerAttributeService._run_inference`` (20 s centre crop, ``Wav2Vec2FeatureExtractor`` with
``do_normalize``). A forward hook on the model records each clip's logits, so the per-clip
probabilities (not only the top class) are in the output. The segments are the reference RTTM
speakers of B3 (Karpathy 2, ES2004a 4, IS1009a 4 speakers). Output ``outputs.json``:
``speakers: [{recording, speaker, sex (AMI participants.xml), windows, clips: [{start, end,
samples, probs}], votes, clip_count, label, confidence}]``.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oracle_common as oc


def main() -> int:
    parser = oc.base_parser(__doc__ or '')
    args = parser.parse_args()
    paths = oc.read_inputs('b3/*.json')

    def compute():
        oc.bootstrap_app()
        import torch

        from app.core.constants import SPEAKER_SHORT_SEGMENT_MIN_DURATION
        from app.services import speaker_attribute_service as sas
        from app.services.audio_segment_utils import (
            center_window,
            merge_adjacent_segments,
            select_top_segments,
        )
        from app.tasks import speaker_attribute_inference as inference

        oc.set_threads(args.threads)
        service = sas.SpeakerAttributeService(force_cpu=True)
        service.load_models()  # production load path: the repo id resolves in the pinned cache
        logits_seen: list = []
        service._model.register_forward_hook(lambda _m, _i, out: logits_seen.append(out.logits))

        extracted: dict[tuple[float, float], int] = {}
        real_extract = inference.extract_audio_segment_np

        def recording_extract(source, start, duration, **kwargs):
            audio = real_extract(source, start, duration, **kwargs)
            extracted[(start, duration)] = 0 if audio is None else len(audio)
            return audio

        inference.extract_audio_segment_np = recording_extract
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
                items = [
                    (speaker_id, center_window(seg, sas.max_clip_seconds())) for seg in selected
                ]
                logits_seen.clear()
                probs, clip_counts = inference._run_gender_inference_parallel(
                    doc['audio'], items, service
                )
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
                            'probs': {sas.GENDER_ID2LABEL[i]: p[i] for i in range(len(p))},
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
    )  # fmt: skip
    return 0


if __name__ == '__main__':
    sys.exit(main())
