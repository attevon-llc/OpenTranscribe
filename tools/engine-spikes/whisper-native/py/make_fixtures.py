#!/usr/bin/env python3
"""Writes the CPU test fixtures of the native Whisper spike from the reference code itself.

    scripts/bench/run-in-v070.sh tools/engine-spikes/whisper-native/py/make_fixtures.py \
        [--tokenizer PATH/tokenizer.json]

No model runs here: every expected value comes from calling the oracle's own functions on
small synthetic inputs, so the Rust ports are checked against the code they port.

- mel.json:    faster-whisper 1.2.1 FeatureExtractor (filters and features of a test signal)
- timing.json: transformers' `_dynamic_time_warping` and `_median_filter`, the same
               algorithms as CTranslate2's `negative_dtw` and CPU MedianFilter
- words.json:  faster-whisper's `find_alignment` grouping, `merge_punctuations` and
               `add_word_timestamps`, with CTranslate2's `align` and the tokenizer replaced by
               planted values
- windows.json: `collect_chunks` windows (through fw_windows.window_ranges) and
               `SpeechTimestampsMap` restores
- tokenizer_fw.json (with --tokenizer): `get_suppressed_tokens`, `sot_sequence` and
               `split_to_word_tokens` on the real large-v3 tokenizer, for the ignored
               tokenizer tests (run them with OT_WHISPER_TOKENIZER pointing at the same file)

Runs in the pinned v0.7.0 image (scripts/bench/run-in-v070.sh; --rw the output directory).
"""

from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import math
import random
from pathlib import Path
from types import SimpleNamespace

import faster_whisper.transcribe as fwt
import numpy as np
import torch
from faster_whisper.feature_extractor import FeatureExtractor
from faster_whisper.vad import SpeechTimestampsMap
from transformers.models.whisper.generation_whisper import _dynamic_time_warping, _median_filter

OUT = Path(__file__).resolve().parent.parent / 'tests' / 'fixtures'
SR = 16000


def test_signal(n: int, scale: float, silence: int) -> np.ndarray:
    """The deterministic signal `mel.rs` regenerates (float64 maths, then float32)."""
    i = np.arange(n, dtype=np.float64)
    t = i / SR
    env = (i % 97) / 97.0
    x = 0.5 * np.sin(2 * math.pi * 440.0 * t) + 0.25 * env * np.sin(2 * math.pi * 1234.5 * t + 0.3)
    x = scale * x
    x[:silence] = 0.0
    return x.astype(np.float32)


def mel_fixture() -> dict:
    cases = []
    # a loud window, and a near-silent one whose max - 8 falls below the 1e-10 floor
    for n_mels, samples, scale, silence in [(128, 8000 + 37, 1.0, 0), (80, 6400, 1e-5, 3200)]:
        fe = FeatureExtractor(feature_size=n_mels)
        feats = fe(test_signal(samples, scale, silence))[..., :-1]  # as the batched pipeline
        cases.append(
            {
                'n_mels': n_mels,
                'samples': samples,
                'scale': scale,
                'silence': silence,
                'frames': int(feats.shape[1]),
                'filters': fe.mel_filters.astype(np.float32).ravel().tolist(),
                'features': feats.astype(np.float32).ravel().tolist(),
            }
        )
    return {'cases': cases}


def timing_fixture(rng: random.Random) -> dict:
    dtw = []
    for n, m in [(3, 5), (4, 12), (7, 40), (12, 60), (5, 5), (1, 9)]:
        x = np.array(
            [[rng.choice([-1.0, -0.5, 0.0, 0.25, 1.0]) for _ in range(m)] for _ in range(n)],
            dtype=np.float32,
        )
        # a planted diagonal so most paths are informative, ties elsewhere exercise the rule
        for i in range(n):
            x[i, min(m - 1, i * m // n)] += 2.0
        text, time = _dynamic_time_warping(-x)
        dtw.append(
            {
                'n': n,
                'm': m,
                'x': x.ravel().tolist(),
                'text_indices': [int(v) for v in text],
                'time_indices': [int(v) for v in time],
            }
        )
    median = []
    for width, length in [(7, 20), (7, 4), (7, 3), (3, 9), (7, 8)]:
        row = torch.tensor(
            [[[round(rng.uniform(-3, 3), 3) for _ in range(length)]]], dtype=torch.float32
        )
        out = _median_filter(row, width)
        median.append({'width': width, 'row': row.ravel().tolist(), 'out': out.ravel().tolist()})
    return {'dtw': dtw, 'median': median}


WORDS = [
    ' Hello',
    ',',
    ' world',
    '.',
    ' "',
    'Quote',
    '"',
    ' (',
    'aside',
    ')',
    ' Is',
    ' it',
    '?',
    ' Yes',
    '!',
    ' 日本',
    '。',
    ' -',
    'dash',
    ' ok',
    ':',
    ' end',
]


def random_path(rows: int, cols: int, rng: random.Random) -> list[tuple[int, int]]:
    """A monotone path from (0, 0) to (rows - 1, cols - 1) with random frames per row.

    Some rows get no frame of their own (a vertical step), as DTW paths do."""
    cuts = sorted(rng.randint(1, cols) for _ in range(rows - 1))
    bounds = [0, *cuts, cols]
    lengths = [max(0, bounds[r + 1] - bounds[r]) for r in range(rows)]
    if lengths[0] == 0:
        lengths[0], lengths[-1] = 1, lengths[-1] - 1
    path = [(0, 0)]
    path += [(0, j) for j in range(1, lengths[0])]
    j = lengths[0] - 1
    for r in range(1, rows):
        if lengths[r] > 0:
            j += 1
        path.append((r, j))
        for _ in range(lengths[r] - 1):
            j += 1
            path.append((r, j))
    assert path[-1] == (rows - 1, cols - 1), path[-1]
    return path


def words_case(rng: random.Random, eot: int) -> dict:
    """One window: planted words, an alignment path and probabilities through faster-whisper."""
    n_words = rng.randint(0, 9)
    words, word_tokens, tok = [], [], 100
    for _ in range(n_words):
        k = rng.randint(1, 3)
        words.append(rng.choice(WORDS))
        word_tokens.append(list(range(tok, tok + k)))
        tok += k
    text_tokens = [t for wt in word_tokens for t in wt]
    words_eot, word_tokens_eot = words + ['<|endoftext|>'], word_tokens + [[eot]]
    # every third window is slow speech, so the 0.7 s cap on the median duration binds
    slow = rng.random() < 0.34
    hi = 1500 if slow else 400
    cols = rng.randint(max(2, len(text_tokens) + 1, hi // 3 if slow else 2), hi)
    path = random_path(len(text_tokens) + 1, cols, rng)
    probs = [round(rng.uniform(0.05, 1.0), 4) for _ in text_tokens]
    tokenizer = SimpleNamespace(
        eot=eot, sot_sequence=[], split_to_word_tokens=lambda _t: (words_eot, word_tokens_eot)
    )
    result = SimpleNamespace(alignments=path, text_token_probs=probs)
    fake = SimpleNamespace(
        tokens_per_second=50, model=SimpleNamespace(align=lambda *_a, **_k: [result])
    )
    alignment = fwt.WhisperModel.find_alignment(fake, tokenizer, [text_tokens], None, 0)[0]
    offset = 0.0 if rng.random() < 0.25 else round(rng.uniform(0, 3000), 3)
    duration = round(rng.uniform(0.5, 30.0), 3)
    return {
        'words': words_eot,
        'word_tokens': word_tokens_eot,
        'probs': probs,
        'text_indices': [p[0] for p in path],
        'time_indices': [p[1] for p in path],
        'expected_timings': copy.deepcopy(
            [
                {
                    **a,
                    'start': float(a['start']),
                    'end': float(a['end']),
                    'probability': float(a['probability']),
                }
                for a in alignment
            ]
        ),
        'seek': int(offset * 100),
        'offset': offset,
        'duration': duration,
        'tokens': text_tokens + [eot],
    }, alignment


def words_fixture(rng: random.Random) -> dict:
    eot = 50257
    batches = []
    for _ in range(40):
        last = round(rng.uniform(0, 100), 2)
        cases, alignments, segments = [], [], []
        for _ in range(rng.randint(1, 4)):
            case, alignment = words_case(rng, eot)
            cases.append(case)
            alignments.append(alignment)
            # a later segment start than the words reaches the segment-start rule, which the
            # batched pipeline itself does not hit
            case['sub_start'] = case['offset'] + (
                rng.uniform(0.6, 2.0) if rng.random() < 0.3 else 0
            )
            segments.append(
                [
                    {
                        'seek': case['seek'],
                        'start': case['sub_start'],
                        'end': case['offset'] + case['duration'],
                        'tokens': case['tokens'],
                    }
                ]
            )
        fake = SimpleNamespace(frames_per_second=100, find_alignment=lambda *_a, al=alignments: al)
        new_last = fwt.WhisperModel.add_word_timestamps(
            fake,
            segments,
            SimpleNamespace(eot=eot),
            None,
            0,
            '"\'“¿([{-',
            '"\'.。,，!！?？:：”)]}、',
            last,
        )
        batches.append(
            {
                'last_speech_timestamp': last,
                'windows': cases,
                'new_last_speech_timestamp': float(new_last),
                'segments': [
                    [
                        {
                            'start': float(s['start']),
                            'end': float(s['end']),
                            'words': [
                                {k: float(v) if k != 'word' else v for k, v in w.items()}
                                for w in s['words']
                            ],
                        }
                        for s in seg
                    ]
                    for seg in segments
                ],
            }
        )
    merge = []
    for _ in range(30):
        alignment = [
            {'word': rng.choice(WORDS + [' ', '']), 'tokens': [rng.randint(0, 9)]}
            for _ in range(rng.randint(0, 7))
        ]
        before = copy.deepcopy(alignment)
        fwt.merge_punctuations(alignment, '"\'“¿([{-', '"\'.。,，!！?？:：”)]}、')
        merge.append({'input': before, 'output': alignment})
    return {'eot': eot, 'batches': batches, 'merge': merge}


def tokenizer_fixture(path: Path) -> dict:
    import tokenizers
    from faster_whisper.tokenizer import Tokenizer

    hf = tokenizers.Tokenizer.from_file(str(path))
    tok = Tokenizer(hf, multilingual=True, task='transcribe', language='en')
    ja = Tokenizer(hf, multilingual=True, task='transcribe', language='ja')
    texts = [
        ' Hello, world. "Quoted" (aside) - dash?',
        " It's 3.5% of 1,000 people!",
        ' naïve café — résumé',
        ' 日本語のテキストです。',
    ]
    splits = []
    for text in texts:
        ids = tok.encode(text) + [tok.eot]
        for t in (tok, ja):
            w, wt = t.split_to_word_tokens(ids)
            splits.append(
                {'language': t.language_code, 'tokens': ids, 'words': w, 'word_tokens': wt}
            )
    return {
        'suppress_tokens': list(fwt.get_suppressed_tokens(tok, [-1])),
        'sot_sequence_en': tok.sot_sequence,
        'prompt_en': tok.sot_sequence + [tok.no_timestamps],
        'blank': tok.encode(' ')[0],
        'splits': splits,
    }


def fw_windows():
    """fw_windows.py, loaded by path: `python -I` does not put this directory on sys.path."""
    spec = importlib.util.spec_from_file_location(
        'fw_windows', Path(__file__).with_name('fw_windows.py')
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def windows_fixture(rng: random.Random) -> list[dict]:
    fw = fw_windows()
    cases = []
    for _ in range(12):
        n = rng.randint(SR, 400 * SR)
        speech, t = [], rng.randint(0, 3 * SR)
        while True:
            length = (
                rng.randint(SR // 4, 40 * SR)
                if rng.random() < 0.1
                else rng.randint(SR // 4, 12 * SR)
            )
            if t + length >= n:
                break
            speech.append({'start': t, 'end': t + length})
            t += length + rng.randint(SR // 50, 5 * SR)
        if not speech:
            continue
        ranges, meta = fw.window_ranges(n, speech)
        ts_map = SpeechTimestampsMap(speech, SR)
        total = sum(c['end'] - c['start'] for c in speech) / SR
        restore = []
        for _ in range(40):
            time = np.float64(round(rng.uniform(0, total), 2))
            is_end = rng.random() < 0.2
            index = ts_map.get_chunk_index(float(time), is_end)
            restore.append(
                {
                    'time': float(time),
                    'is_end': is_end,
                    'index': index,
                    'original': float(ts_map.get_original_time(time, index)),
                }
            )
        # exact chunk ends, where is_end changes the answer
        for c in ts_map.chunk_end_sample[:3]:
            time = c / SR
            for is_end in (False, True):
                index = ts_map.get_chunk_index(time, is_end)
                restore.append(
                    {
                        'time': time,
                        'is_end': is_end,
                        'index': index,
                        'original': float(ts_map.get_original_time(np.float64(time), index)),
                    }
                )
        cases.append(
            {
                'samples': n,
                'speech_chunks': speech,
                'restore': restore,
                'windows': [
                    {'offset': float(m['offset']), 'duration': float(m['duration']), 'ranges': r}
                    for m, r in zip(meta, ranges, strict=True)
                ],
            }
        )
    return cases


def write(name: str, data: dict | list) -> None:
    (OUT / name).write_text(json.dumps(data, ensure_ascii=False, separators=(',', ':')) + '\n')
    print('wrote', OUT / name)


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument('--tokenizer', type=Path, help='large-v3 tokenizer.json for tokenizer_fw.json')
    a = ap.parse_args()
    rng = random.Random(20261205)
    write('mel.json', mel_fixture())
    write('timing.json', timing_fixture(rng))
    write('words.json', words_fixture(rng))
    write('windows.json', windows_fixture(rng))
    if a.tokenizer:
        write('tokenizer_fw.json', tokenizer_fixture(a.tokenizer))


if __name__ == '__main__':
    main()
