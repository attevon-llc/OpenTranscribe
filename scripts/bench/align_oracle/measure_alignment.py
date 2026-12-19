#!/usr/bin/env python3
"""RF-AL measurement helpers: segments out of an engine result, the reference aligner, hypotheses.

Run with scripts/bench/run-in-v070.sh, the pinned v0.7.0 image (torch, torchaudio, transformers and
whisperx 3.8.6 are installed there; nothing is installed for this).

    segments    one engine ``JobResult`` (.pb) to ``{"segments": [{start, end, words}]}``
    reference   WhisperX 3.8.6 ``align`` (torchaudio ``forced_align`` over ``transformers``
                ``Wav2Vec2ForCTC``) on the CPU over such a segments file; prints a JSON document in
                the shape of the Rust ``align_bench`` example
    hyp         a segments file to an ``ot-parity-hyp/v1`` document for ``score_asr_parity.py``
    score       word start and end error of segments files against the parity references, by the
                scorer's own word matching (``parity.asr_metrics``), on unrounded times
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path
from typing import cast

REPO = Path(__file__).resolve().parents[3]
SAMPLE_RATE = 16000


def cmd_segments(a: argparse.Namespace) -> int:
    """Write the segments of a result file."""
    sys.path.insert(0, str(REPO / 'backend'))
    from app.engine_client._gen import engine_pb2 as pb

    result = pb.JobResult()
    result.ParseFromString(a.pb.read_bytes())
    segments = [
        {
            'start': s.start_s,
            'end': s.end_s,
            'words': [{'w': w.word, 'start': w.start_s, 'end': w.end_s} for w in s.words],
        }
        for s in result.segments
    ]
    doc = {
        'word_timing': result.provenance.word_timing,
        'audio_duration_s': result.audio_duration_s,
        'stage_s': dict(result.stage_timings.seconds),
        'segments': segments,
    }
    a.out.write_text(json.dumps(doc) + '\n')
    print(f'{a.out}: {len(segments)} segments, {sum(len(s["words"]) for s in segments)} words')
    return 0


def _words_of(segment: dict) -> list[str]:
    return [w['w'].strip() for w in segment['words']]


def cmd_reference(a: argparse.Namespace) -> int:
    """Re-time the segments with WhisperX's own aligner on the CPU."""
    import numpy as np
    import torch
    from scipy.io import wavfile
    from whisperx.alignment import align, load_align_model

    torch.set_num_threads(a.threads)
    started = time.perf_counter()
    model, meta = load_align_model('en', 'cpu', model_name=str(a.model), model_cache_only=True)
    load_s = time.perf_counter() - started
    rate, pcm = wavfile.read(a.wav)
    if rate != SAMPLE_RATE or pcm.ndim != 1:
        raise SystemExit(f'{a.wav}: want 16 kHz mono')
    audio = pcm.astype(np.float32) / 32768.0
    doc = json.loads(a.segments.read_text())
    transcript = [
        {'text': ' '.join(_words_of(s)), 'start': s['start'], 'end': s['end']}
        for s in doc['segments']
    ]
    started, cpu_started = time.perf_counter(), time.process_time()
    with torch.inference_mode():
        aligned = align(transcript, model, meta, audio, 'cpu')
    align_s = time.perf_counter() - started
    cpu_s = time.process_time() - cpu_started
    # WhisperX splits a segment into sentences, so its output holds more segments than it was
    # given; its words come back in order, and only those with an alignable character carry times.
    theirs = [
        w
        for seg in aligned['segments']
        for w in seg.get('words', [])
        if 'start' in w and 'end' in w
    ]
    out, kept, untimed, j = [], 0, 0, 0
    for seg in doc['segments']:
        words = []
        for w, text in zip(seg['words'], _words_of(seg), strict=True):
            if j < len(theirs) and theirs[j]['word'] == text:
                words.append({'w': w['w'], 'start': theirs[j]['start'], 'end': theirs[j]['end']})
                j += 1
                kept += 1
            else:
                words.append(dict(w))
                untimed += 1
        out.append({'start': seg['start'], 'end': seg['end'], 'words': words})
    audio_s = len(pcm) / SAMPLE_RATE
    print(
        json.dumps(
            {
                'device': f'whisperx-3.8.6-cpu-{a.threads}t',
                'audio_s': audio_s,
                'load_s': load_s,
                'align_s': align_s,
                'cpu_s': cpu_s,
                'rtf': align_s / audio_s,
                'words_retimed': kept,
                'words_untimed': untimed,
                'segments': out,
            }
        )
    )
    return 0


def cmd_hyp(a: argparse.Namespace) -> int:
    """Write a hypothesis document from segments."""
    doc = json.loads(a.segments.read_text())
    words = [
        {'w': w['w'], 'start': w['start'], 'end': w['end'], 'speaker': 'S0', 'p': None}
        for s in doc['segments']
        for w in s['words']
    ]
    out = {
        'schema': 'ot-parity-hyp/v1',
        'recording_id': a.recording,
        'system': a.system,
        'system_meta': {},
        'duration_s': a.duration,
        'words': words,
        'turns': [],
    }
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(out) + '\n')
    return 0


def _stats(deltas: list[float]) -> dict[str, float | int]:
    """Absolute error summary of signed word-time deltas, seconds."""
    a = sorted(abs(x) for x in deltas)
    out: dict[str, float | int] = {
        'n': len(a),
        'median_abs_s': statistics.median(a),
        'p90_abs_s': a[int(0.9 * (len(a) - 1))],
        'bias_s': statistics.median(deltas),
    }
    bias = statistics.median(deltas)
    corrected = sorted(abs(x - bias) for x in deltas)
    out['bias_corrected_median_abs_s'] = statistics.median(corrected)
    for ms in (20, 50, 100, 200):
        out[f'pct_within_{ms}ms'] = 100.0 * sum(1 for x in a if x <= ms / 1000 + 1e-9) / len(a)
    out['bias_corrected_pct_within_100ms'] = (
        100.0 * sum(1 for x in corrected if x <= 0.1 + 1e-9) / len(corrected)
    )
    return out


def cmd_score(a: argparse.Namespace) -> int:
    """Score `NAME=SEGMENTS.json` legs of one recording against its reference."""
    sys.path.insert(0, str(REPO / 'scripts'))
    from parity import asr_metrics
    from parity.schema import load_reference, parse_hypothesis

    ref = load_reference(a.ref)
    result = {}
    for spec in a.leg:
        name, path = spec.split('=', 1)
        doc = json.loads(Path(path).read_text())
        words = [
            {'w': w['w'], 'start': w['start'], 'end': w['end'], 'speaker': 'S0', 'p': None}
            for s in doc['segments']
            for w in s['words']
        ]
        hyp = parse_hypothesis(
            {
                'schema': 'ot-parity-hyp/v1',
                'recording_id': ref.recording_id,
                'system': name,
                'system_meta': {},
                'duration_s': a.duration,
                'words': words,
                'turns': [],
            }
        )
        c = asr_metrics.count_recording(ref, hyp)
        result[name] = {
            'start': _stats(c.start_deltas),
            'end': _stats(c.end_deltas),
            'wer_errors': c.wer_errors,
            'ref_words': c.ref_words,
            'hyp_words': len(words),
        }
    print(json.dumps(result, indent=1))
    return 0


def main() -> int:
    """Dispatch the commands."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('segments')
    p.add_argument('--pb', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    p.set_defaults(fn=cmd_segments)
    p = sub.add_parser('reference')
    p.add_argument('--model', type=Path, required=True)
    p.add_argument('--wav', type=Path, required=True)
    p.add_argument('--segments', type=Path, required=True)
    p.add_argument('--threads', type=int, default=4)
    p.set_defaults(fn=cmd_reference)
    p = sub.add_parser('hyp')
    p.add_argument('--segments', type=Path, required=True)
    p.add_argument('--recording', required=True)
    p.add_argument('--system', required=True)
    p.add_argument('--duration', type=float, required=True)
    p.add_argument('--out', type=Path, required=True)
    p.set_defaults(fn=cmd_hyp)
    p = sub.add_parser('score')
    p.add_argument('--ref', type=Path, required=True)
    p.add_argument('--duration', type=float, required=True)
    p.add_argument('--leg', action='append', required=True, help='NAME=SEGMENTS.json')
    p.set_defaults(fn=cmd_score)
    a = ap.parse_args()
    return cast(int, a.fn(a))


if __name__ == '__main__':
    raise SystemExit(main())
