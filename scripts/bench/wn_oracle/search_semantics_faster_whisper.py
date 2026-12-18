#!/usr/bin/env python3
# /// script
# requires-python = "==3.12.*"
# dependencies = [
#   "faster-whisper==1.2.1",
#   "numpy==2.4.6",
# ]
# ///
r"""Record faster-whisper's host-side decoding rules, for ot-whisper's search module (LN-C3).

No model is loaded and nothing is decoded: faster-whisper 1.2.1's own functions are called
with scripted inputs (a stand-in for the CTranslate2 model and the tokenizer), and their
outputs are written as a JSON fixture that ``engine/crates/ot-whisper/tests/faster_whisper.rs``
replays. Sections:

- ``defaults``: the signature defaults of ``WhisperModel.transcribe`` and
  ``BatchedInferencePipeline.transcribe``;
- ``compression``: ``get_compression_ratio`` and ``str.strip`` on 200 texts;
- ``fallback``: ``generate_with_fallback`` over 250 scripted sequences of attempt results;
- ``segments``: ``_split_segments_by_timestamps`` on 300 token sequences;
- ``hallucination``: ``generate_segments`` with ``hallucination_silence_threshold`` on 400
  scripted windows (stubbed model, tokenizer and word timings; the real seek loop), recording
  the segments it yields and the seek of the next window.

CPU only, no network, about a second. Seeded, so the output is byte-identical run to run.

    backend/venv/bin/python -I scripts/bench/wn_oracle/search_semantics_faster_whisper.py \
        --out engine/crates/ot-whisper/tests/fixtures/faster_whisper_search.json

Exit 0 on success, 2 on bad arguments.
"""

from __future__ import annotations

import argparse
import contextlib
import inspect
import json
import logging
import math
import random
import struct
from pathlib import Path
from types import SimpleNamespace
from typing import Any


class SeededRandom(random.Random):
    """Seeded generator for reproducible fixtures; never used for secrets."""


WORDS = [
    'the',
    'a',
    'of',
    'and',
    'to',
    'in',
    'is',
    'you',
    'that',
    'it',
    'he',
    'was',
    'for',
    'on',
    'are',
    'as',
    'with',
    'his',
    'they',
    'at',
    'be',
    'this',
    'have',
    'from',
    'or',
    'one',
    'had',
    'by',
    'word',
    'but',
    'not',
    'what',
    'all',
    'were',
    'we',
    'when',
    'your',
    'can',
    'said',
    'there',
    'use',
    'an',
    'each',
]
UNICODE = ['你好世界，谢谢。', 'Grüße, Straße', 'مرحبا بالعالم', 'こんにちは', '😀 ok']
SPACES = [' ', '\t', '\n', '　', ' ', ' ', '\u001c', '\u001f', '\u0085', '​']


def f32(value: float) -> float:
    """Rounds to the nearest float32, as CTranslate2 returns scores."""
    return float(struct.unpack('<f', struct.pack('<f', value))[0])


def random_text(rng: random.Random, max_words: int = 60) -> str:
    """Return random text, sometimes repeated or ending in Unicode, of up to ``max_words`` words."""
    if rng.random() < 0.3:
        unit = ' '.join(rng.choice(WORDS) for _ in range(rng.randint(1, 4)))
        text = (unit + ' ') * rng.randint(1, max_words // 2)
    else:
        text = ' '.join(rng.choice(WORDS) for _ in range(rng.randint(0, max_words)))
    if rng.random() < 0.25:
        text += rng.choice(UNICODE) * rng.randint(1, 4)
    if rng.random() < 0.4:
        text = ''.join(rng.choice(SPACES) for _ in range(rng.randint(1, 3))) + text
    if rng.random() < 0.4:
        text += ''.join(rng.choice(SPACES) for _ in range(rng.randint(1, 3)))
    return text


def defaults() -> dict[str, Any]:
    """Return the default arguments of the faster-whisper model and batched pipeline calls."""
    from faster_whisper import BatchedInferencePipeline, WhisperModel

    def of(function: Any) -> dict[str, Any]:
        return {
            name: parameter.default
            for name, parameter in inspect.signature(function).parameters.items()
            if parameter.default is not inspect.Parameter.empty
            and isinstance(parameter.default, (int, float, bool, list, tuple, type(None)))
        }

    return {
        'sequential': of(WhisperModel.transcribe),
        'batched': of(BatchedInferencePipeline.transcribe),
    }


def compression(rng: random.Random) -> list[dict[str, Any]]:
    """Return compression-ratio cases for a fixed and random set of texts."""
    from faster_whisper.transcribe import get_compression_ratio

    texts = ['', ' ', 'a', '\u001c\u001dx\u001e\u001f', '​x​'] + [
        random_text(rng) for _ in range(195)
    ]
    return [{'text': t, 'ratio': get_compression_ratio(t), 'stripped': t.strip()} for t in texts]


class ScriptedModel:
    """Stands in for ``ctranslate2.models.Whisper``: returns the scripted results in order."""

    def __init__(self, results: list[dict[str, Any]]) -> None:
        """Store the scripted generation results to return in order."""
        self.results = list(results)
        self.calls: list[dict[str, Any]] = []
        self.returned: list[Any] = []

    def generate(self, _encoder_output: Any, _prompts: Any, **kwargs: Any) -> list[Any]:
        """Record the generation arguments and return the next scripted result."""
        self.calls.append(
            {
                k: kwargs.get(k)
                for k in (
                    'beam_size',
                    'patience',
                    'num_hypotheses',
                    'sampling_topk',
                    'sampling_temperature',
                )
            }
        )
        r = self.results.pop(0)
        result = SimpleNamespace(
            sequences_ids=[r['tokens']], scores=[r['score']], no_speech_prob=r['no_speech_prob']
        )
        self.returned.append(result)
        return [result]


class ScriptedTokenizer:
    """Tokenizer stub that decodes token tuples from a fixed table."""

    def __init__(self, texts: dict[tuple[int, ...], str]) -> None:
        """Store the token-tuple to text table."""
        self.texts = texts

    def decode(self, tokens: list[int]) -> str:
        """Return the scripted text for ``tokens``."""
        return self.texts[tuple(tokens)]


def maybe(rng: random.Random, value: float) -> float | None:
    """Return ``value``, or ``None`` with a 15 percent chance."""
    return None if rng.random() < 0.15 else value


def fallback(rng: random.Random) -> list[dict[str, Any]]:
    """Return temperature-fallback cases computed with faster-whisper's own decision code."""
    from faster_whisper.transcribe import WhisperModel

    cases = []
    for index in range(250):
        temperatures = [0.0] + sorted(
            round(rng.uniform(0.05, 1.2), 2) for _ in range(rng.randint(0, 5))
        )
        options = SimpleNamespace(
            temperatures=temperatures,
            best_of=rng.choice([1, 2, 5]),
            beam_size=rng.choice([1, 2, 5]),
            patience=rng.choice([1.0, 1.5, 2.0]),
            length_penalty=rng.choice([1.0, 1.0, 0.6, 0.0]),
            repetition_penalty=1.0,
            no_repeat_ngram_size=0,
            suppress_blank=True,
            suppress_tokens=[],
            max_initial_timestamp=1.0,
            max_new_tokens=None,
            compression_ratio_threshold=maybe(rng, rng.choice([2.4, 1.8, 3.0])),
            log_prob_threshold=maybe(rng, rng.choice([-1.0, -0.5, -1.5])),
            no_speech_threshold=maybe(rng, rng.choice([0.6, 0.3, 0.9])),
        )
        attempts: list[dict[str, Any]] = []
        texts: dict[tuple[int, ...], str] = {}
        for attempt in range(len(temperatures)):
            length = rng.choice([0, 1, 3, 10, 40])
            tokens = [index * 100 + attempt] * length if length else []
            text = random_text(rng, max_words=16)
            texts.setdefault(tuple(tokens), text)
            raw = (
                -float('inf')
                if length == 0
                else rng.uniform(-2.5, -0.05) * length ** (1 - options.length_penalty)
            )
            attempts.append(
                {
                    'tokens': tokens,
                    'length': length,
                    'score': f32(raw),
                    'no_speech_prob': f32(rng.random()),
                    'text': texts[tuple(tokens)],
                }
            )
        model = object.__new__(WhisperModel)
        model.model = ScriptedModel(attempts)
        scripted = model.model
        model.max_length = 448
        model.time_precision = 0.02
        model.logger = logging.getLogger('scripted')
        result, avg_logprob, temperature, ratio = model.generate_with_fallback(
            None, [1], ScriptedTokenizer(texts), options
        )
        cases.append(
            {
                'options': {
                    k: v for k, v in vars(options).items() if k not in ('suppress_tokens',)
                },
                'attempts': [{k: v for k, v in a.items() if k != 'tokens'} for a in attempts],
                'calls': scripted.calls,
                'kept_attempt': next(i for i, r in enumerate(scripted.returned) if r is result),
                'kept_avg_logprob': avg_logprob,
                'kept_temperature': temperature,
                'kept_compression_ratio': ratio,
            }
        )
    return cases


TIMESTAMP_BEGIN = 50365


def timestamp_tokens(rng: random.Random) -> list[int]:
    """A timestamp-mode hypothesis (text ids below 50257), sometimes malformed on purpose."""
    shape = rng.random()
    if shape < 0.1:
        return [rng.randrange(0, 50257) for _ in range(rng.randint(0, 6))]
    if shape < 0.15:
        return [TIMESTAMP_BEGIN] * rng.randint(1, 3)
    tokens, position = [], rng.randint(0, 40)
    for _ in range(rng.randint(1, 6)):
        tokens.append(TIMESTAMP_BEGIN + position)
        tokens += [rng.randrange(0, 50257) for _ in range(rng.randint(1, 5))]
        position = min(1500, position + rng.randint(0, 300))
        tokens.append(TIMESTAMP_BEGIN + position)
    ending = rng.random()
    if ending < 0.4:
        tokens.pop()  # single timestamp ending replaced by text
        tokens.append(rng.randrange(0, 50257))
    elif ending < 0.6:
        tokens += [rng.randrange(0, 50257), TIMESTAMP_BEGIN + min(1500, position + 5)]
    return tokens


def segments(rng: random.Random) -> list[dict[str, Any]]:
    """Return segment-splitting cases computed with faster-whisper's own code."""
    from faster_whisper.transcribe import WhisperModel

    model = object.__new__(WhisperModel)
    model.time_precision = 0.02
    model.input_stride = 2
    tokenizer = SimpleNamespace(timestamp_begin=TIMESTAMP_BEGIN)
    cases = []
    for _ in range(300):
        tokens = timestamp_tokens(rng)
        offset = round(rng.uniform(0, 3600), 3)
        duration = round(rng.uniform(0.3, 30.0), 3)
        size = int(math.ceil(duration) * 100) if rng.random() < 0.5 else rng.randint(1, 3000)
        seek = rng.choice([0, rng.randint(0, 360000)])
        split, new_seek, single = model._split_segments_by_timestamps(
            tokenizer=tokenizer,
            tokens=tokens,
            time_offset=offset,
            segment_size=size,
            segment_duration=duration,
            seek=seek,
        )
        cases.append(
            {
                'tokens': tokens,
                'time_offset': offset,
                'segment_size': size,
                'segment_duration': duration,
                'seek': seek,
                'segments': [
                    {'start': s['start'], 'end': s['end'], 'tokens': s['tokens']} for s in split
                ],
                'new_seek': new_seek,
                'single_timestamp_ending': single,
            }
        )
    return cases


class NextWindowError(Exception):
    """Raised when generate_segments starts its second window."""


def scripted_words(rng: random.Random, start: float, end: float) -> list[dict[str, Any]]:
    """Words inside [start, end]: some improbable, very short or very long; some punctuation."""
    words, cursor = [], start
    for _ in range(rng.choice([0, 1, 2, 3, 5, 9])):
        duration = rng.choice([0.02, 0.1, 0.3, 0.6, 2.5, 4.0])
        begin = round(cursor + rng.choice([0.0, 0.1, 1.5]), 2)
        finish = round(min(end, begin + duration), 2)
        if begin > end:
            break
        text = rng.choice([' so', ' we', ' Thank', ' you', '.', '?', ',', ' okay'])
        words.append(
            {
                'word': text,
                'start': begin,
                'end': finish,
                'probability': round(rng.choice([0.05, 0.1, 0.4, 0.9, 0.99]), 2),
            }
        )
        cursor = finish
    return words


def window_tokens(rng: random.Random, size: int) -> list[int]:
    """A timestamp-mode hypothesis whose timestamps fit a window of ``size`` frames."""
    limit = max(1, size // 2)
    cuts = sorted(rng.sample(range(limit + 1), k=min(limit + 1, rng.randint(2, 7))))
    tokens = []
    for index, position in enumerate(cuts):
        tokens.append(TIMESTAMP_BEGIN + position)
        if index and index < len(cuts) - 1:
            tokens.append(TIMESTAMP_BEGIN + position)
        if index < len(cuts) - 1:
            tokens += [rng.randrange(0, 50257) for _ in range(rng.randint(1, 4))]
    if rng.random() < 0.4:
        tokens.append(rng.randrange(0, 50257))  # unfinished last segment
    return tokens


def hallucination_case(rng: random.Random) -> dict[str, Any]:
    """Build one hallucination-detection case with random window and timing data."""
    import numpy as np
    from faster_whisper.transcribe import WhisperModel

    content_frames = rng.choice([rng.randint(3500, 30000), rng.randint(600, 3000)])
    window_seek = rng.choice([0, rng.randint(0, content_frames - 400)])
    threshold = rng.choice([0.5, 1.0, 2.0, 3.0])
    size = min(3000, content_frames - window_seek)
    tokens = window_tokens(rng, size)

    model = object.__new__(WhisperModel)
    model.feature_extractor = SimpleNamespace(time_per_frame=0.01, nb_max_frames=3000)
    model.frames_per_second = 100
    model.time_precision = 0.02
    model.input_stride = 2
    model.logger = logging.getLogger('scripted')
    tokenizer = SimpleNamespace(timestamp_begin=TIMESTAMP_BEGIN, decode=lambda _tokens: 'x')
    time_offset = window_seek * 0.01
    split, split_seek, single = model._split_segments_by_timestamps(
        tokenizer=tokenizer,
        tokens=tokens,
        time_offset=time_offset,
        segment_size=size,
        segment_duration=size * 0.01,
        seek=window_seek,
    )
    words = [scripted_words(rng, s['start'], s['end']) for s in split]

    def add_word_timestamps(
        segments: list[list[dict[str, Any]]], *_args: Any, **_kwargs: Any
    ) -> float:
        for segment, scripted in zip(segments[0], words, strict=True):
            segment['words'] = [dict(w) for w in scripted]
        return 0.0

    real_split = model._split_segments_by_timestamps
    seen: list[int] = []

    def split_once(**kwargs: Any) -> Any:
        seen.append(kwargs['seek'])
        if len(seen) > 1:
            raise NextWindowError
        return real_split(**kwargs)

    result = SimpleNamespace(sequences_ids=[tokens], no_speech_prob=0.0)
    model.encode = lambda _segment: None
    model.get_prompt = lambda *_a, **_k: [1]
    model.generate_with_fallback = lambda *_a, **_k: (result, -0.1, 0.0, 1.0)
    model.add_word_timestamps = add_word_timestamps
    model._split_segments_by_timestamps = split_once
    options = SimpleNamespace(
        clip_timestamps=[window_seek / 100],
        initial_prompt=None,
        multilingual=False,
        without_timestamps=False,
        prefix=None,
        hotwords=None,
        no_speech_threshold=None,
        word_timestamps=True,
        prepend_punctuations='',
        append_punctuations='',
        hallucination_silence_threshold=threshold,
        condition_on_previous_text=True,
        prompt_reset_on_temperature=0.5,
    )
    yielded: list[list[float]] = []
    with contextlib.suppress(NextWindowError):
        yielded.extend(
            [segment.start, segment.end]
            for segment in model.generate_segments(
                np.zeros((1, content_frames + 1), np.float32), tokenizer, options, False
            )
        )
    return {
        'window_seek': window_seek,
        'split_seek': split_seek,
        'single_timestamp_ending': single,
        'time_offset': time_offset,
        'segment_duration': size * 0.01,
        'window_end_time': float((window_seek + 3000) * 0.01),
        'content_duration': float(content_frames * 0.01),
        'content_frames': content_frames,
        'threshold': threshold,
        'segments': [
            {'start': s['start'], 'end': s['end'], 'words': w}
            for s, w in zip(split, words, strict=True)
        ],
        'yielded': yielded,
        'next_seek': seen[1] if len(seen) > 1 else None,
    }


def hallucination(rng: random.Random) -> list[dict[str, Any]]:
    """Return the hallucination-detection cases."""
    return [hallucination_case(rng) for _ in range(400)]


def main() -> int:
    """Write the faster-whisper search-semantics fixture JSON and return the exit status."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument('--out', type=Path, required=True, help='fixture JSON to write')
    args = parser.parse_args()
    import faster_whisper

    rng = SeededRandom(20261205)
    fixture = {
        'generator': 'scripts/bench/wn_oracle/search_semantics_faster_whisper.py',
        'faster_whisper': faster_whisper.__version__,
        'defaults': defaults(),
        'compression': compression(rng),
        'fallback': fallback(rng),
        'segments': segments(rng),
        'hallucination': hallucination(rng),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    # NaN and infinities are written as JSON strings so a strict parser can read them.
    text = json.dumps(fixture, sort_keys=True, allow_nan=True)
    text = text.replace('-Infinity', '"-inf"').replace('Infinity', '"inf"').replace('NaN', '"nan"')
    args.out.write_text(text + '\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
