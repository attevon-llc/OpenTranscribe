#!/usr/bin/env python3
"""Write the P7 golden: top-2 speaker identification in raw cosine, the batch matcher's contract.

The batch matcher (``backend/app/services/speaker_matching/``) asks OpenSearch for the nearest
profile centroids with a ``cosinesimil`` kNN query and converts each hit with
``app.utils.cosine_space.raw_cosine_from_opensearch_score``. The engine's live matcher scores the
same profiles on the host. Both must give the same top-2 profile ids and the same raw cosines, so
this golden fixes a profile set and a set of queries and records the answer under that contract:
the query and the profiles are L2-normalised, scored by cosine, ranked, and each score is also
recorded in OpenSearch's space, ``(1 + cosine) / 2``, through the repo's own conversion helpers,
so the two spaces cannot be confused in the port.

What this does **not** do: it does not query a live OpenSearch (that is a stack run, not a lane
run), and the reference here is our own code and numpy, not a third-party implementation. A wave
run compares it with the real index. Embeddings are 256-d (the WeSpeaker space of ``speakers_v5``)
with 4-decimal values, deliberately **not** unit length: the matcher must normalise the query
(plan G-2).

    backend/venv/bin/python scripts/live_goldens/gen_voiceprint.py [--check]
"""

from __future__ import annotations

import random
import sys
from pathlib import Path
from typing import Any

import golden_io
import numpy as np
import refs

OUT = refs.REPO / 'engine' / 'crates' / 'ot-engine-live' / 'tests' / 'fixtures' / 'voiceprint'
SEED = 20261206
SEEDS = {'base': SEED}
COMMAND = 'backend/venv/bin/python scripts/live_goldens/gen_voiceprint.py'
CODE_UNDER_TEST = refs.REPO / 'backend' / 'app' / 'utils' / 'cosine_space.py'
DIM = 256
PROFILES = 40
TOP_K = 2


def conversions() -> Any:
    """Imports the backend's cosine-space helpers (pure functions, no app startup)."""
    sys.path.insert(0, str(refs.REPO / 'backend'))
    from app.utils import cosine_space

    return cosine_space


def vector(rng: random.Random, base: np.ndarray | None = None, noise: float = 1.0) -> np.ndarray:
    """A 256-d vector: gaussian, or ``base`` plus ``noise`` of gaussian; scaled off unit length."""
    fresh = np.array([rng.gauss(0.0, 1.0) for _ in range(DIM)])
    v = fresh if base is None else base + noise * fresh
    return np.round(v * rng.uniform(0.5, 3.0), 4)


def unit(v: np.ndarray) -> np.ndarray:
    """L2-normalised copy."""
    return v / np.linalg.norm(v)


def build(_refs_dir: Path) -> dict[str, dict[str, Any]]:
    """Returns the golden documents, keyed by file name."""
    golden_io.deterministic()
    cs = conversions()
    rng = random.Random(SEED)
    profiles = [vector(rng) for _ in range(PROFILES)]
    queries: list[tuple[str, np.ndarray]] = []
    for i in (0, 7, 19, 33):
        queries.append((f'near_profile_{i}', vector(rng, profiles[i], 0.15)))
    queries.append(('between_3_and_4', vector(rng, profiles[3] + profiles[4], 0.1)))
    queries.append(
        ('between_20_and_21_close', vector(rng, profiles[20] * 0.6 + profiles[21] * 0.4, 0.05))
    )
    queries += [(f'stranger_{i}', vector(rng)) for i in range(3)]
    queries.append(('scaled_down_profile_5', np.round(profiles[5] * 0.01, 6)))
    matrix = np.stack([unit(p) for p in profiles])
    cases = []
    for name, q in queries:
        raw = matrix @ unit(q)
        order = np.argsort(-raw, kind='stable')[:TOP_K]
        top = []
        for idx in order:
            cosine = float(raw[idx])
            score = cs.opensearch_score_from_raw_cosine(cosine)
            top.append(
                {
                    'profile': int(idx),
                    'cosine': cosine,
                    'opensearch_score': score,
                    'roundtrip': cs.raw_cosine_from_opensearch_score(score),
                }
            )
        cases.append({'name': name, 'query': [float(x) for x in q], 'top': top})
    doc = {
        'schema': 'ot-live-golden-voiceprint/v1',
        **refs.provenance([], Path(__file__).resolve(), COMMAND, SEEDS, [CODE_UNDER_TEST]),
        'dim': DIM,
        'top_k': TOP_K,
        'note': 'profiles and queries are not unit length; ids are indexes into profiles',
        'profiles': [[float(x) for x in p] for p in profiles],
        'cases': cases,
    }
    return {'voiceprint.json': doc}


def main(argv: list[str] | None = None) -> int:
    """Generates or checks the golden; returns the exit code."""
    args = golden_io.parser(__doc__ or '', OUT).parse_args(argv)
    docs = build(args.refs_dir)
    return golden_io.finish(
        docs, args.out, args.check, 'backend/venv/bin/python scripts/live_goldens/gen_voiceprint.py'
    )


if __name__ == '__main__':
    sys.exit(main())
