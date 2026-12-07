#!/usr/bin/env python3
"""Write the P2 golden: Silero's ``VADIterator`` run on scripted probabilities.

The reference (snakers4/silero-vad ``src/silero_vad/utils_vad.py``, the commit pinned in
``refs.toml``) is imported unmodified and given a stub model that returns the next scripted
probability for each 512-sample window. That is exactly the engine's situation: it already has
the probability of every window (``ot-engine-vad``) and needs the iterator's decisions over that
stream. Each case records, per window, what the iterator returned (``start`` or ``end`` sample).

Needs ``torch`` (the reference decorates ``__call__`` with ``torch.no_grad``); CPU only::

    CUDA_VISIBLE_DEVICES= backend/venv/bin/python scripts/live_goldens/gen_vad_iter.py [--check]
"""

from __future__ import annotations

import random
import sys
from pathlib import Path
from typing import Any

import golden_io
import refs

HERE = Path(__file__).resolve().parent
OUT = refs.REPO / 'engine' / 'crates' / 'ot-engine-vad' / 'tests' / 'fixtures' / 'live'
REF_FILE = 'src/silero_vad/utils_vad.py'
WINDOW = 512
SAMPLE_RATE = 16000
SEED = 20261206
SEEDS = {'base': SEED, 'seeded_N': 'base + N'}
COMMAND = 'CUDA_VISIBLE_DEVICES= backend/venv/bin/python scripts/live_goldens/gen_vad_iter.py'


def runs(*parts: tuple[float, int]) -> list[float]:
    """Expands ``(probability, frames)`` runs into a per-window probability list."""
    return [golden_io.f32(p) for p, n in parts for _ in range(n)]


def scripted_cases() -> list[dict[str, Any]]:
    """Returns the hand-written probability sequences, each named for what it exercises."""
    quiet, loud = 0.05, 0.9
    default = {'threshold': 0.5, 'neg_threshold': None, 'min_silence_ms': 100, 'speech_pad_ms': 30}
    long_silence = {**default, 'min_silence_ms': 600}
    return [
        {
            'name': 'clean_turn',
            'params': default,
            'probs': runs((quiet, 10), (loud, 30), (quiet, 40)),
        },
        {
            'name': 'short_dip_is_not_an_end',
            'params': long_silence,
            'probs': runs((quiet, 5), (loud, 20), (quiet, 8), (loud, 20), (quiet, 40)),
        },
        {
            'name': 'long_pause_ends_the_turn',
            'params': long_silence,
            'probs': runs((quiet, 5), (loud, 20), (quiet, 60), (loud, 20), (quiet, 60)),
        },
        {
            'name': 'speech_at_sample_zero',
            'params': default,
            'probs': runs((loud, 15), (quiet, 30)),
        },
        {
            'name': 'back_to_back_turns_clamp_the_pad',
            'params': {**default, 'speech_pad_ms': 200},
            'probs': runs((quiet, 4), (loud, 20), (quiet, 5), (loud, 20), (quiet, 20)),
        },
        {
            'name': 'between_thresholds_keeps_the_turn',
            'params': default,
            'probs': runs((quiet, 4), (loud, 10), (0.4, 20), (loud, 10), (quiet, 20)),
        },
        {
            'name': 'probability_equal_to_threshold_starts',
            'params': default,
            'probs': runs((quiet, 4), (0.5, 3), (quiet, 20)),
        },
        {
            'name': 'float32_of_0_35_against_the_default_neg_threshold',
            'params': default,
            'probs': runs((quiet, 3), (loud, 6), (0.35, 12), (quiet, 12)),
        },
        {
            'name': 'explicit_neg_threshold',
            'params': {**default, 'neg_threshold': 0.45},
            'probs': runs((quiet, 3), (loud, 6), (0.4, 8), (loud, 4), (0.4, 8), (quiet, 8)),
        },
        {
            'name': 'stream_ends_inside_speech',
            'params': default,
            'probs': runs((quiet, 5), (loud, 25)),
        },
        {'name': 'nothing_but_silence', 'params': default, 'probs': runs((quiet, 50))},
    ]


def seeded_case(index: int, params: dict[str, Any]) -> dict[str, Any]:
    """Returns a long random sequence of speech and silence runs with jittered probabilities."""
    rng = random.Random(SEED + index)
    probs: list[float] = []
    speaking = rng.random() < 0.5
    while len(probs) < 1500:
        length = rng.randint(2, 60)
        for _ in range(length):
            base = rng.uniform(0.55, 0.99) if speaking else rng.uniform(0.0, 0.3)
            if rng.random() < 0.06:
                base = rng.uniform(0.2, 0.7)
            probs.append(golden_io.f32(base))
        speaking = not speaking
    return {'name': f'seeded_{index}', 'params': params, 'probs': probs}


def all_cases() -> list[dict[str, Any]]:
    """Returns every case: the scripted ones, then seeded noise under three parameter sets."""
    base = {'threshold': 0.5, 'neg_threshold': None, 'min_silence_ms': 100, 'speech_pad_ms': 30}
    seeded = [
        base,
        {**base, 'min_silence_ms': 320},
        {
            **base,
            'threshold': 0.7,
            'neg_threshold': 0.4,
            'min_silence_ms': 600,
            'speech_pad_ms': 100,
        },
    ]
    return scripted_cases() + [seeded_case(i, p) for i, p in enumerate(seeded)]


def run_case(module: Any, torch: Any, case: dict[str, Any]) -> dict[str, Any]:
    """Runs the reference iterator over one case; returns the case with its events."""

    class ScriptedModel:
        """The model stand-in: the next scripted probability, as the iterator's ``.item()`` wants."""

        def __init__(self, probs: list[float]) -> None:
            self.probs = probs
            self.pos = 0

        def reset_states(self) -> None:
            self.pos = 0

        def __call__(self, _x: Any, _sr: int) -> Any:
            p = self.probs[self.pos]
            self.pos += 1
            return torch.tensor(p, dtype=torch.float32)

    p = case['params']
    model = ScriptedModel(case['probs'])
    it = module.VADIterator(
        model,
        threshold=p['threshold'],
        sampling_rate=SAMPLE_RATE,
        min_silence_duration_ms=p['min_silence_ms'],
        speech_pad_ms=p['speech_pad_ms'],
        neg_threshold=p['neg_threshold'],
    )
    window = torch.zeros(WINDOW)
    events = []
    for frame in range(len(case['probs'])):
        res = it(window)
        if res is not None:
            ((kind, sample),) = res.items()
            events.append({'frame': frame, 'kind': kind, 'sample': sample})
    return {**case, 'events': events}


def build(refs_dir: Path) -> dict[str, dict[str, Any]]:
    """Returns the golden documents, keyed by file name."""
    root = refs.reference_root('silero_vad', refs_dir)
    import torch

    golden_io.deterministic()
    module = golden_io.import_file('silero_vad_utils_vad', root / REF_FILE)
    header = refs.provenance(['silero_vad'], Path(__file__).resolve(), COMMAND, SEEDS)
    doc = {
        'schema': 'ot-live-golden-vad-iter/v1',
        **header,
        'window_samples': WINDOW,
        'sample_rate': SAMPLE_RATE,
        'note': 'probs are float32-exact; the iterator compares them with python floats',
        'cases': [run_case(module, torch, c) for c in all_cases()],
    }
    return {'vad_iter.json': doc}


def main(argv: list[str] | None = None) -> int:
    """Generates or checks the golden; returns the exit code."""
    args = golden_io.parser(__doc__ or '', OUT).parse_args(argv)
    try:
        docs = build(args.refs_dir)
    except refs.RefError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    return golden_io.finish(docs, args.out, args.check, COMMAND)


if __name__ == '__main__':
    sys.exit(main())
