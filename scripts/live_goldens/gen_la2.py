#!/usr/bin/env python3
"""Write the P1 golden: whisper_streaming's LocalAgreement-2, trimming and prompt.

The reference (ufal/whisper_streaming ``whisper_online.py``, the commit pinned in ``refs.toml``)
is imported unmodified: its module-level ``import librosa`` and ``import soundfile`` are satisfied
with empty stand-ins, because neither is called by the classes driven here (they load audio files).
``OnlineASRProcessor`` is then driven with a scripted ``ASRBase`` whose ``transcribe`` returns the
hypothesis the case scripts for that update, so no model runs. The audio is silence of the right
length; the reference only reads its length.

A case is a "world": a true word stream with absolute times and decoder segments. Before every
update the world says what a decoder would return for the current audio buffer, from the
processor's own ``buffer_time_offset``: the true words inside the buffer, with seeded edits at the
tail (substitution, a dropped word, a spurious word, time jitter). The golden records, per
update, that hypothesis (buffer-relative times, as the reference's ``ts_words`` returns them) and
what the reference did with it: the prompt it passed to ``transcribe``, the words it committed, the
tentative tail, the trim point and the audio length left. A port that is fed the recorded
hypotheses must reproduce every output.

    backend/venv/bin/python scripts/live_goldens/gen_la2.py [--check]
"""

from __future__ import annotations

import random
import sys
import types
from pathlib import Path
from typing import Any

import golden_io
import numpy as np
import refs

OUT = refs.REPO / 'engine' / 'crates' / 'ot-engine-live' / 'tests' / 'fixtures' / 'la2'
REF_FILE = 'whisper_online.py'
RATE = 16000
SEED = 20261206
SEEDS = {'base': SEED, 'seeded_NN': 'base + NN'}
COMMAND = 'backend/venv/bin/python scripts/live_goldens/gen_la2.py'
VOCAB = [
    'the',
    'of',
    'and',
    'to',
    'in',
    'that',
    'it',
    'was',
    'for',
    'on',
    'are',
    'as',
    'with',
    'they',
    'be',
    'at',
    'one',
    'have',
    'this',
    'from',
    'by',
    'hot',
    'word',
    'but',
    'what',
    'some',
    'we',
    'can',
    'out',
    'other',
    'were',
    'all',
    'there',
    'when',
    'up',
    'use',
    'your',
    'how',
    'said',
    'an',
    'each',
    'she',
    'which',
    'do',
    'their',
    'time',
    'if',
    'will',
    'way',
    'about',
    'many',
    'then',
    'them',
    'write',
    'would',
    'like',
    'so',
    'these',
    'her',
    'long',
    'make',
    'thing',
]
ALTERNATIVES = {'the': 'a', 'was': 'is', 'they': 'we', 'can': 'could', 'will': 'would', 'she': 'he'}


def w(start: float, end: float, text: str) -> list[Any]:
    """One decoder word, ``[start, end, text]``."""
    return [start, end, text]


def stub_audio_modules() -> None:
    """Gives ``whisper_online`` its two audio imports without installing them."""
    for name in ('librosa', 'soundfile'):
        sys.modules.setdefault(name, types.ModuleType(name))


def make_world(rng: random.Random, seconds: float, sep: str) -> dict[str, Any]:
    """Returns true words (absolute times) and segment ends for roughly ``seconds`` of speech."""
    words: list[list[Any]] = []
    ends: list[float] = []
    t = rng.uniform(0.2, 0.8)
    while t < seconds:
        for k in range(rng.randint(3, 9)):
            dur = round(rng.uniform(0.18, 0.5), 3)
            text = rng.choice(VOCAB)
            words.append([round(t, 3), round(t + dur, 3), text])
            t += dur + round(rng.uniform(0.0, 0.12), 3)
            del k
        words[-1][2] += rng.choice(['.', ',', '?'])
        ends.append(words[-1][1])
        t += rng.choice([0.0, 0.0, 0.4, 1.2, 2.5])
    if sep == '':
        for w in words:
            w[2] = ' ' + w[2]
    return {'words': words, 'ends': ends}


def decoder_view(
    world: dict[str, Any], offset: float, buf_end: float, rng: random.Random, noise: bool
) -> dict[str, Any]:
    """What a decoder returns for the buffer ``[offset, buf_end]``: buffer-relative words and ends."""
    inside = [w for w in world['words'] if w[0] >= offset - 1e-9 and w[1] <= buf_end + 1e-9]
    out: list[list[Any]] = []
    for i, (a, b, text) in enumerate(inside):
        in_tail = buf_end - b < 2.0
        if noise and in_tail and rng.random() < 0.3:
            core = text.rstrip('.,?')
            stripped_lead = core.lstrip()
            sub = ALTERNATIVES.get(stripped_lead, stripped_lead + 's')
            text = core.replace(stripped_lead, sub) + text[len(core) :]
        if noise and in_tail and i > 0 and rng.random() < 0.12:
            continue
        shift = round(rng.uniform(-0.04, 0.04), 3) if noise else 0.0
        a2, b2 = round(a + shift, 3), round(b + shift, 3)
        if out and a2 < out[-1][1]:
            a2 = out[-1][1]
        b2 = max(b2, a2 + 0.01)
        out.append([a2, b2, text])
        if noise and in_tail and rng.random() < 0.08:
            out.append([b2, round(b2 + 0.1, 3), ' uh' if text.startswith(' ') else 'uh'])
    rel = [[round(a - offset, 3), round(b - offset, 3), t] for a, b, t in out]
    seg_ends = [round(e - offset, 3) for e in world['ends'] if offset < e <= buf_end + 1e-9]
    if inside and (not seg_ends or seg_ends[-1] < round(inside[-1][1] - offset, 3)):
        seg_ends.append(round(inside[-1][1] - offset, 3))
    return {'words': rel, 'ends': seg_ends}


def drive(wo: Any, case: dict[str, Any]) -> dict[str, Any]:
    """Runs the reference over one case; returns the case with its per-update records.

    ``case['hypotheses']`` is the written-out list of decoder results (relative to the buffer);
    without it the case is a seeded world and the decoder's answer is derived from the
    processor's own buffer offset before every update.
    """
    rng = random.Random(case['seed'])
    sep = case['sep']
    world = None if 'hypotheses' in case else make_world(rng, case['seconds'], sep)
    chunk_s = case['chunk_s']
    prompts: list[str] = []
    pending: dict[str, Any] = {}

    class ScriptedASR(wo.ASRBase):
        """Replays the hypothesis the driver put in ``pending``; no model, no audio decoding."""

        def __init__(self) -> None:
            self.sep = sep
            self.logfile = sys.stderr

        def transcribe(self, _audio: Any, init_prompt: str = '') -> dict[str, Any]:
            prompts.append(init_prompt)
            return pending

        def ts_words(self, res: dict[str, Any]) -> list[tuple[float, float, str]]:
            return [(a, b, t) for a, b, t in res['words']]

        def segments_end_ts(self, res: dict[str, Any]) -> list[float]:
            return list(res['ends'])

    proc = wo.OnlineASRProcessor(
        ScriptedASR(), tokenizer=None, buffer_trimming=tuple(case['trimming'])
    )
    count = len(case['hypotheses']) if world is None else None
    if world is not None:
        horizon = world['words'][-1][1] + 2 * chunk_s
        count = int(horizon / chunk_s) + 1
    steps: list[dict[str, Any]] = []
    for k in range(count):
        proc.insert_audio_chunk(np.zeros(int(chunk_s * RATE), dtype=np.float32))
        pending.clear()
        if world is None:
            hyp = case['hypotheses'][k]
            pending.update({'words': hyp, 'ends': [hyp[-1][1]] if hyp else []})
        else:
            buf_end = proc.buffer_time_offset + len(proc.audio_buffer) / RATE
            pending.update(
                decoder_view(world, proc.buffer_time_offset, buf_end, rng, case['noise'])
            )
        offset_before = proc.buffer_time_offset
        before = len(proc.commited)
        proc.process_iter()
        steps.append(
            {
                'audio_added_samples': int(chunk_s * RATE),
                'offset_before': offset_before,
                'hypothesis': pending['words'],
                'segment_ends': pending['ends'],
                'prompt': prompts[-1],
                'committed': [list(w) for w in proc.commited[before:]],
                'tentative': [list(w) for w in proc.transcript_buffer.complete()],
                'buffer_time_offset': proc.buffer_time_offset,
                'audio_samples': len(proc.audio_buffer),
                'last_commited_time': proc.transcript_buffer.last_commited_time,
            }
        )
    tail = proc.finish()
    return {
        'name': case['name'],
        'sep': sep,
        'chunk_s': chunk_s,
        'trimming': case['trimming'],
        'steps': steps,
        'finish': {
            'start': tail[0],
            'end': tail[1],
            'text': tail[2],
            'buffer_time_offset': proc.buffer_time_offset,
        },
        'all_committed': [list(w) for w in proc.commited],
    }


def written(name: str, hypotheses: list[list[list[Any]]], sep: str = ' ') -> dict[str, Any]:
    """A case with written-out hypotheses: one buffer, one-second chunks, the default trimming."""
    return {
        'name': name,
        'seed': 0,
        'sep': sep,
        'chunk_s': 1.0,
        'trimming': ['segment', 15],
        'hypotheses': hypotheses,
    }


def textbook_cases() -> list[dict[str, Any]]:
    """Written-out hypothesis sequences: growth, a changed word, the seam n-gram, a gap."""
    return [
        written(
            'prefix_growth',
            [
                [w(0.0, 0.4, 'Hello'), w(0.4, 0.9, 'everyone'), w(0.9, 1.1, 'and')],
                [
                    w(0.0, 0.4, 'Hello'),
                    w(0.4, 0.9, 'everyone'),
                    w(0.9, 1.1, 'and'),
                    w(1.1, 1.7, 'welcome'),
                    w(1.7, 1.9, 'to'),
                ],
                [
                    w(0.0, 0.4, 'Hello'),
                    w(0.4, 0.9, 'everyone'),
                    w(0.9, 1.1, 'and'),
                    w(1.1, 1.7, 'welcome'),
                    w(1.7, 1.9, 'to'),
                    w(1.9, 2.1, 'the'),
                    w(2.1, 2.6, 'show'),
                ],
            ],
        ),
        written(
            'changed_word_blocks_the_commit',
            [
                [w(0.0, 0.5, 'we'), w(0.5, 1.0, 'saw'), w(1.0, 1.5, 'it')],
                [w(0.0, 0.5, 'we'), w(0.5, 1.0, 'sat'), w(1.0, 1.5, 'it'), w(1.5, 2.0, 'there')],
                [
                    w(0.0, 0.5, 'we'),
                    w(0.5, 1.0, 'sat'),
                    w(1.0, 1.5, 'it'),
                    w(1.5, 2.0, 'there'),
                    w(2.0, 2.4, 'too'),
                ],
            ],
        ),
        written(
            'case_and_punctuation_differ',
            [
                [w(0.0, 0.5, 'Yes'), w(0.5, 1.0, 'sir.')],
                [w(0.0, 0.5, 'yes'), w(0.5, 1.0, 'sir'), w(1.0, 1.4, 'thanks')],
                [w(0.0, 0.5, 'yes'), w(0.5, 1.0, 'sir'), w(1.0, 1.4, 'thanks'), w(1.4, 1.9, 'a')],
            ],
        ),
        written(
            'seam_ngram_is_dropped',
            [
                [w(0.0, 0.5, 'one'), w(0.5, 1.0, 'two'), w(1.0, 1.5, 'three')],
                [w(0.0, 0.5, 'one'), w(0.5, 1.0, 'two'), w(1.0, 1.5, 'three'), w(1.5, 2.0, 'four')],
                [w(1.0, 1.5, 'three'), w(1.5, 2.0, 'four'), w(2.0, 2.5, 'five')],
                [
                    w(1.0, 1.5, 'three'),
                    w(1.5, 2.0, 'four'),
                    w(2.0, 2.5, 'five'),
                    w(2.5, 3.0, 'six'),
                ],
            ],
        ),
        written(
            'leading_space_words',
            [
                [w(0.0, 0.5, ' so'), w(0.5, 1.0, ' it')],
                [w(0.0, 0.5, ' so'), w(0.5, 1.0, ' it'), w(1.0, 1.5, ' goes')],
                [w(0.0, 0.5, ' so'), w(0.5, 1.0, ' it'), w(1.0, 1.5, ' goes'), w(1.5, 2.0, ' on')],
            ],
            sep='',
        ),
        written(
            'empty_hypotheses', [[], [w(0.0, 0.5, 'a')], [], [w(0.0, 0.5, 'a'), w(0.5, 1.0, 'b')]]
        ),
    ]


def seeded_cases() -> list[dict[str, Any]]:
    """Twenty seeded worlds: chunk sizes, trimming thresholds and separators varied."""
    chunks = [1.0, 1.0, 0.5, 2.0]
    trims = [15, 5, 8, 10]
    cases = []
    for i in range(20):
        cases.append(
            {
                'name': f'seeded_{i:02d}',
                'seed': SEED + i,
                'sep': ' ' if i % 2 == 0 else '',
                'chunk_s': chunks[i % 4],
                'trimming': ['segment', trims[(i // 2) % 4]],
                'noise': True,
                'seconds': 30.0,
            }
        )
    return cases


def build(refs_dir: Path) -> dict[str, dict[str, Any]]:
    """Returns the golden documents, keyed by file name."""
    golden_io.deterministic()
    stub_audio_modules()
    root = refs.reference_root('whisper_streaming', refs_dir)
    wo = golden_io.import_file('whisper_online', root / REF_FILE)
    cases = [drive(wo, c) for c in textbook_cases() + seeded_cases()]
    doc = {
        'schema': 'ot-live-golden-la2/v1',
        **refs.provenance(['whisper_streaming'], Path(__file__).resolve(), COMMAND, SEEDS),
        'sample_rate': RATE,
        'step': (
            'per update: the audio added, the buffer-relative hypothesis the decoder returned and its '
            'segment ends (inputs); the prompt passed to the decoder, the words committed, the '
            'tentative tail, the buffer offset and audio left after trimming (outputs)'
        ),
        'cases': cases,
    }
    return {'la2.json': doc}


def main(argv: list[str] | None = None) -> int:
    """Generates or checks the golden; returns the exit code."""
    args = golden_io.parser(__doc__ or '', OUT).parse_args(argv)
    try:
        docs = build(args.refs_dir)
    except refs.RefError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    return golden_io.finish(
        docs, args.out, args.check, 'backend/venv/bin/python scripts/live_goldens/gen_la2.py'
    )


if __name__ == '__main__':
    sys.exit(main())
