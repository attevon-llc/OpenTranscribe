#!/usr/bin/env python3
"""Write the P4 golden for a cap far above the speakers heard: diart's clustering, 42 speakers.

The live engine does not cap the number of speakers (diart's own default is 20), so its port runs
with ``max_speakers = 200``. This golden runs the unmodified ``OnlineSpeakerClustering`` of the
pinned diart commit with that cap over 42 true speakers, each introduced with a long turn and then
mixed with the others, so the unbounded path is checked against diart itself.

It is a separate generator so that ``clustering.json`` stays byte-identical: the stream builders
and the loader come from ``gen_diart.py`` (whose hash is recorded as an input), and the loop is the
one of ``gen_diart.run_cluster_case`` with this scenario's plan.

    CUDA_VISIBLE_DEVICES= backend/venv/bin/python scripts/live_goldens/gen_diart_many.py [--check]
"""

from __future__ import annotations

import math
import random
import sys
from pathlib import Path
from typing import Any

import gen_diart as base
import golden_io
import numpy as np
import refs

OUT = base.OUT
N_TRUE = 42
MAX_SPEAKERS = 200
MIN_HEARD = 40
SEPARATION = 0.2
SEED = base.SEED + 200
SEEDS = {'base': SEED}
COMMAND = 'CUDA_VISIBLE_DEVICES= backend/venv/bin/python scripts/live_goldens/gen_diart_many.py'
PARAMS = {'tau_active': 0.5, 'rho_update': 0.2, 'delta_new': 0.6, 'max_speakers': MAX_SPEAKERS}


def separated_prototypes(rng: random.Random) -> list[list[float]]:
    """``N_TRUE`` random prototypes, each at cosine below ``SEPARATION`` of every earlier one."""
    protos: list[list[float]] = []
    while len(protos) < N_TRUE:
        cand = [rng.gauss(0.0, 1.0) for _ in range(base.DIM)]
        norm = math.sqrt(sum(x * x for x in cand))
        if all(
            sum(a * b for a, b in zip(cand, p, strict=True))
            / (norm * math.sqrt(sum(x * x for x in p)))
            < SEPARATION
            for p in protos
        ):
            protos.append(cand)
    return protos


def plan(rng: random.Random) -> list[list[tuple[int, float]]]:
    """Each speaker introduced alone twice with a long turn, then 100 mixed steps of 1 to 3."""
    steps = [[(t, round(rng.uniform(0.5, 0.9), 2))] for t in range(N_TRUE) for _ in range(2)]
    for _ in range(100):
        who = rng.sample(range(N_TRUE), rng.randint(1, 3))
        steps.append([(t, round(rng.uniform(0.3, 0.9), 2)) for t in who])
    return steps


def run(mods: Any) -> dict[str, Any]:
    """Runs ``OnlineSpeakerClustering.identify`` over the plan; returns the case."""
    import torch
    from pyannote.core import SlidingWindow, SlidingWindowFeature

    rng = random.Random(SEED)
    protos = separated_prototypes(rng)
    clustering = mods.clustering.OnlineSpeakerClustering(
        PARAMS['tau_active'], PARAMS['rho_update'], PARAMS['delta_new'], 'cosine', MAX_SPEAKERS
    )
    res = base.WINDOW_S / base.CLUSTER_FRAMES
    steps = []
    for k, speakers in enumerate(plan(rng)):
        step = base.cluster_step(rng, protos, speakers)
        seg = SlidingWindowFeature(
            np.array(step['segmentation'], dtype=np.float64),
            SlidingWindow(start=k * base.STEP_S, duration=res, step=res),
        )
        emb = np.array(
            [[math.nan] * base.DIM if e is None else e for e in step['embeddings']],
            dtype=np.float64,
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
    if len(active) < MIN_HEARD:
        raise refs.RefError(f'only {len(active)} centres for {N_TRUE} speakers: change the seed')
    return {
        'name': 'forty_two_speakers_cap_200',
        'params': PARAMS,
        'true_speakers': N_TRUE,
        'local_speakers': base.LOCAL,
        'dim': base.DIM,
        'steps': steps,
        'final_centers': {
            'indices': [int(c) for c in active],
            'rows': [[float(v) for v in clustering.centers[c]] for c in active],
        },
    }


def build(refs_dir: Path) -> dict[str, dict[str, Any]]:
    """Returns the golden documents, keyed by file name."""
    root = refs.reference_root('diart', refs_dir)
    mods = base.load_diart(root)
    golden_io.deterministic()
    header = refs.provenance(
        ['diart'], Path(__file__).resolve(), COMMAND, SEEDS, [Path(base.__file__).resolve()]
    )
    doc = {
        'schema': 'ot-live-golden-diart-clustering/v1',
        **header,
        'note': 'embeddings: null is NaN; map pairs are [local, global]; centres follow the active set',
        'cases': [run(mods)],
    }
    return {'clustering_many.json': doc}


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
