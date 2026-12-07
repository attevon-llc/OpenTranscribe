#!/usr/bin/env python3
"""Write the P4 and P5 goldens: diart's incremental clustering and its delayed aggregation.

The reference (juanmc2005/diart, the commit pinned in ``refs.toml``) is imported unmodified.
``diart/__init__.py`` pulls in the whole pipeline (pyannote.audio models, rx, optuna), so the
package is registered as an empty namespace pointing at the pinned sources and only the modules a
golden needs are imported: ``mapping``, ``blocks.clustering``, ``blocks.aggregation`` and
``blocks.utils`` (``Binarize``). They import ``torch`` (a tensor cast and ``torchaudio``), so this
runs where torch is installed; CPU only.

**P4, clustering** (``OnlineSpeakerClustering.identify``). Inputs per step are a segmentation
window (frames x 3 local speakers) and 3 embeddings (``null`` = NaN, which diart treats as
inactive). The model step is out of scope on purpose (plan C-4): our embeddings come from another
path, so the fixtures start after it. Recorded per step: the local -> global map, the active
centres and a checksum of the centre matrix; per case the final centres. Embeddings are 32-d with
4-decimal values (the algorithm is dimension-free, and 256-d would only make the file large).

**P5, aggregation and binarise** (``DelayedAggregation`` with the Hamming strategy and ``loose``
cropping, then ``Binarize``), driven exactly as ``blocks/diarization.py`` lines 195-230 do: append
the window to a buffer, aggregate the buffer, binarise, drop the oldest window once the buffer
holds ``latency / step`` of them. One input stream is replayed at latency 0.5, 1.0 and 2.0 s.

    CUDA_VISIBLE_DEVICES= backend/venv/bin/python scripts/live_goldens/gen_diart.py [--check]

``run_diart_container.sh`` runs the same generator in a throwaway ``python:3.12-slim`` container
with CPU wheels, which is how the coordinator proves the goldens do not depend on this venv.
"""

from __future__ import annotations

import importlib
import importlib.machinery
import importlib.util
import math
import random
import sys
import types
from pathlib import Path
from typing import Any

import golden_io
import numpy as np
import refs

OUT = refs.REPO / 'engine' / 'crates' / 'ot-engine-live' / 'tests' / 'fixtures' / 'diart'
SEED = 20261206
SEEDS = {'base': SEED, 'clustering_scenario_N': 'base + N', 'aggregation_stream': 'base + 100'}
COMMAND = 'CUDA_VISIBLE_DEVICES= backend/venv/bin/python scripts/live_goldens/gen_diart.py'
LOCAL = 3
DIM = 32
CLUSTER_FRAMES = 20
AGG_FRAMES = 100
WINDOW_S = 5.0
STEP_S = 0.5
TAU_BINARIZE = 0.6


def load_diart(root: Path) -> types.SimpleNamespace:
    """Imports the pinned modules without running ``diart/__init__.py``."""
    src = root / 'src' / 'diart'
    for name, path in (('diart', src), ('diart.blocks', src / 'blocks')):
        spec = importlib.machinery.ModuleSpec(name, None, is_package=True)
        spec.submodule_search_locations = [str(path)]
        sys.modules[name] = importlib.util.module_from_spec(spec)
    return types.SimpleNamespace(
        clustering=importlib.import_module('diart.blocks.clustering'),
        aggregation=importlib.import_module('diart.blocks.aggregation'),
        utils=importlib.import_module('diart.blocks.utils'),
    )


# ---------------------------------------------------------------- P4: clustering


def prototypes(rng: random.Random, n: int) -> list[list[float]]:
    """``n`` well-separated random speaker prototypes."""
    return [[rng.gauss(0.0, 1.0) for _ in range(DIM)] for _ in range(n)]


def window(rng: random.Random, coverage: float | None) -> list[float]:
    """One local speaker's activation over the window: a run of ``coverage`` of it, else near zero."""
    values = [round(rng.uniform(0.0, 0.1), 3) for _ in range(CLUSTER_FRAMES)]
    if coverage is not None:
        run = max(1, math.ceil(coverage * CLUSTER_FRAMES))
        start = rng.randint(0, CLUSTER_FRAMES - run)
        for i in range(start, start + run):
            values[i] = round(rng.uniform(0.7, 1.0), 3)
    return values


def cluster_step(
    rng: random.Random, protos: list[list[float]], speakers: list[tuple[int, float]]
) -> dict[str, Any]:
    """Builds one step: ``speakers`` are ``(true id, coverage)``, placed in random local slots."""
    slots = rng.sample(range(LOCAL), LOCAL)
    columns: list[list[float]] = [window(rng, None) for _ in range(LOCAL)]
    embeddings: list[list[float] | None] = [None] * LOCAL
    for (true, coverage), slot in zip(speakers, slots, strict=False):
        columns[slot] = window(rng, coverage)
        embeddings[slot] = [round(p + rng.gauss(0.0, 0.5), 4) for p in protos[true]]
    for slot in range(LOCAL):
        if embeddings[slot] is None and rng.random() < 0.5:
            embeddings[slot] = [round(rng.gauss(0.0, 1.0), 4) for _ in range(DIM)]
    frames = [[columns[s][f] for s in range(LOCAL)] for f in range(CLUSTER_FRAMES)]
    return {
        'segmentation': frames,
        'embeddings': embeddings,
        'truth': [[t, slot] for (t, _), slot in zip(speakers, slots, strict=False)],
    }


def scenario_steps(
    name: str, rng: random.Random
) -> tuple[int, dict[str, Any], list[list[tuple[int, float]]]]:
    """Returns (true speakers, clustering parameters, the speakers of each step) for a scenario."""
    params = {'tau_active': 0.5, 'rho_update': 0.2, 'delta_new': 0.6, 'max_speakers': 20}

    def cov(lo: float = 0.3, hi: float = 0.9) -> float:
        return round(rng.uniform(lo, hi), 2)

    if name == 'two_speakers':
        return (
            2,
            params,
            [[(i % 2, cov(0.5, 0.9))] if i % 5 else [(0, cov()), (1, cov())] for i in range(30)],
        )
    if name == 'four_speakers':
        return (
            4,
            params,
            [[(t, cov()) for t in rng.sample(range(4), rng.randint(1, 2))] for _ in range(30)],
        )
    if name == 'seven_speakers':
        return (
            7,
            params,
            [
                [(t, cov(0.25, 0.9)) for t in rng.sample(range(7), rng.randint(1, 3))]
                for _ in range(40)
            ],
        )
    if name == 'overlap':
        return (
            3,
            params,
            [
                [(t, cov(0.6, 0.9)) for t in rng.sample(range(3), rng.choice([2, 2, 3]))]
                for _ in range(24)
            ],
        )
    if name == 'short_unseen_speaker':
        steps = [[(0, cov(0.5, 0.9))], [(1, cov(0.5, 0.9))]] * 5
        steps += [[(0, 0.8), (2, 0.1)], [(1, 0.7), (2, 0.1)], [(2, 0.9)], [(0, 0.7), (2, 0.5)]]
        return 3, params, steps
    if name == 'more_speakers_than_max':
        steps = [[(t, cov(0.5, 0.9))] for t in range(5) for _ in range(3)]
        steps += [[(t, cov(0.4, 0.8))] for t in (0, 3, 4, 1, 2)]
        return 5, {**params, 'max_speakers': 3}, steps
    if name == 'diart_ami_thresholds':
        ami = {'tau_active': 0.507, 'rho_update': 0.006, 'delta_new': 1.057, 'max_speakers': 20}
        return (
            3,
            ami,
            [[(t, cov()) for t in rng.sample(range(3), rng.randint(1, 2))] for _ in range(24)],
        )
    raise ValueError(name)


CLUSTER_SCENARIOS = [
    'two_speakers',
    'four_speakers',
    'seven_speakers',
    'overlap',
    'short_unseen_speaker',
    'more_speakers_than_max',
    'diart_ami_thresholds',
]


def run_cluster_case(mods: types.SimpleNamespace, name: str, index: int) -> dict[str, Any]:
    """Runs ``OnlineSpeakerClustering.identify`` over one scenario; returns the case."""
    import torch
    from pyannote.core import SlidingWindow, SlidingWindowFeature

    rng = random.Random(SEED + index)
    n_true, params, plan = scenario_steps(name, rng)
    protos = prototypes(rng, n_true)
    clustering = mods.clustering.OnlineSpeakerClustering(
        params['tau_active'],
        params['rho_update'],
        params['delta_new'],
        'cosine',
        params['max_speakers'],
    )
    res = WINDOW_S / CLUSTER_FRAMES
    steps = []
    for k, speakers in enumerate(plan):
        step = cluster_step(rng, protos, speakers)
        seg = SlidingWindowFeature(
            np.array(step['segmentation'], dtype=np.float64),
            SlidingWindow(start=k * STEP_S, duration=res, step=res),
        )
        emb = np.array(
            [[math.nan] * DIM if e is None else e for e in step['embeddings']], dtype=np.float64
        )
        smap = clustering.identify(seg, torch.from_numpy(emb))
        steps.append(
            {
                **step,
                'map': sorted([int(s), int(t)] for s, t in smap.to_dict().items()),
                'active_centers': sorted(int(c) for c in clustering.active_centers),
                'centers_checksum': float(np.sum(clustering.centers)),
            }
        )
    active = sorted(clustering.active_centers)
    return {
        'name': name,
        'params': params,
        'local_speakers': LOCAL,
        'dim': DIM,
        'steps': steps,
        'final_centers': {
            'indices': [int(c) for c in active],
            'rows': [[float(v) for v in clustering.centers[c]] for c in active],
        },
    }


# ---------------------------------------------------------------- P5: aggregation


def timeline(rng: random.Random, total_s: float) -> list[list[tuple[float, float]]]:
    """Per speaker, the intervals in which it truly speaks."""
    out = []
    for _ in range(LOCAL):
        t, spans = rng.uniform(0.0, 3.0), []
        while t < total_s:
            dur = rng.uniform(0.8, 3.5)
            spans.append((t, t + dur))
            t += dur + rng.uniform(0.6, 4.0)
        out.append(spans)
    return out


def aggregation_input(rng: random.Random, windows: int) -> list[list[list[float]]]:
    """Noisy per-window activation matrices (frames x 3) sampled from one speaker timeline."""
    spans = timeline(rng, windows * STEP_S + WINDOW_S)
    res = WINDOW_S / AGG_FRAMES
    out = []
    for i in range(windows):
        rows = []
        for f in range(AGG_FRAMES):
            t = i * STEP_S + (f + 0.5) * res
            row = []
            for s in range(LOCAL):
                on = any(a <= t < b for a, b in spans[s])
                row.append(
                    round(min(1.0, max(0.0, (0.85 if on else 0.08) + rng.gauss(0.0, 0.12))), 3)
                )
            rows.append(row)
        out.append(rows)
    return out


def run_aggregation(
    mods: types.SimpleNamespace, inputs: list[list[list[float]]], latency: float
) -> dict[str, Any]:
    """Mirrors ``SpeakerDiarization.__call__`` for the prediction branch at one latency."""
    from pyannote.core import SlidingWindow, SlidingWindowFeature

    agg = mods.aggregation.DelayedAggregation(
        STEP_S, latency, strategy='hamming', cropping_mode='loose'
    )
    binarize = mods.utils.Binarize(TAU_BINARIZE)
    res = WINDOW_S / AGG_FRAMES
    buffer: list[Any] = []
    steps = []
    for i, data in enumerate(inputs):
        sw = SlidingWindow(start=i * STEP_S, duration=res, step=res)
        buffer.append(SlidingWindowFeature(np.array(data, dtype=np.float64), sw))
        out = agg(buffer)
        annotation = binarize(out)
        segments = sorted(
            [float(seg.start), float(seg.end), int(label.removeprefix('speaker'))]
            for seg, _, label in annotation.itertracks(yield_label=True)
        )
        steps.append(
            {
                'start': float(out.sliding_window.start),
                'resolution': float(out.sliding_window.step),
                'scores': [[float(v) for v in row] for row in out.data],
                'segments': segments,
                'buffer_len': len(buffer),
            }
        )
        if len(buffer) == agg.num_overlapping_windows:
            buffer = buffer[1:]
    return {'latency': latency, 'overlapping_windows': agg.num_overlapping_windows, 'steps': steps}


def build(refs_dir: Path) -> dict[str, dict[str, Any]]:
    """Returns the golden documents, keyed by file name."""
    root = refs.reference_root('diart', refs_dir)
    mods = load_diart(root)
    golden_io.deterministic()
    header = refs.provenance(['diart'], Path(__file__).resolve(), COMMAND, SEEDS)
    clustering = {
        'schema': 'ot-live-golden-diart-clustering/v1',
        **header,
        'note': 'embeddings: null is NaN; map pairs are [local, global]; centres follow the active set',
        'cases': [run_cluster_case(mods, n, i) for i, n in enumerate(CLUSTER_SCENARIOS)],
    }
    inputs = aggregation_input(random.Random(SEED + 100), 24)
    aggregation = {
        'schema': 'ot-live-golden-diart-aggregation/v1',
        **header,
        'window_s': WINDOW_S,
        'step_s': STEP_S,
        'binarize_threshold': TAU_BINARIZE,
        'frames': AGG_FRAMES,
        'inputs': inputs,
        'runs': [run_aggregation(mods, inputs, latency) for latency in (0.5, 1.0, 2.0)],
    }
    return {'clustering.json': clustering, 'aggregation.json': aggregation}


def main(argv: list[str] | None = None) -> int:
    """Generates or checks the goldens; returns the exit code."""
    args = golden_io.parser(__doc__ or '', OUT).parse_args(argv)
    try:
        docs = build(args.refs_dir)
    except refs.RefError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    return golden_io.finish(docs, args.out, args.check, COMMAND)


if __name__ == '__main__':
    sys.exit(main())
