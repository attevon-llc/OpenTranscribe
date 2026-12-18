"""`inline-cosine`: migrated v5 vector vs the vector a fresh inline diarization run produces (GE-4).

Input is a directory of `<file_uuid>.json` files, at most 20, each:
  {"stored": {"<speaker_uuid>": [[start, end], ...]},        # the stored speaker turns
   "engine": {"turns": {"SPEAKER_00": [[start, end], ...]},   # the inline run's labels
              "centroids": {"SPEAKER_00": [256 floats]}}}
`engine` comes from submitting the stored transcript to the engine with `asr.family = external`
and `return_centroids = true`. This module only does the mapping and the arithmetic; it writes
nothing to the database or to OpenSearch.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from .runner import Runner
from .stack import Stack

MAX_FILES = 20


def overlap(a: list[list[float]], b: list[list[float]]) -> float:
    """Return the total time overlap in seconds between two lists of spans."""
    return sum(max(0.0, min(e1, e2) - max(s1, s2)) for s1, e1 in a for s2, e2 in b)


def map_labels(stored: dict[str, Any], turns: dict[str, Any]) -> dict[str, str]:
    """Engine label -> stored speaker uuid, by maximum time overlap (labels without overlap dropped)."""
    out: dict[str, str] = {}
    for label, spans in turns.items():
        best = max(stored, key=lambda u: overlap(spans, stored[u]), default=None)
        if best is not None and overlap(spans, stored[best]) > 0:
            out[label] = best
    return out


def cosine(a: list[float], b: list[float]) -> float:
    """Return the cosine similarity of two vectors."""
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


def percentile(values: list[float], pct: float) -> float:
    """Return the nearest-rank ``pct`` percentile of ``values``."""
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(pct / 100.0 * len(ordered)) - 1))]


def stats(values: list[float]) -> dict[str, float]:
    """Summarise ``values`` as count, p1, p5 and median."""
    return {
        'n': float(len(values)),
        'p1': percentile(values, 1),
        'p5': percentile(values, 5),
        'median': percentile(values, 50),
    }


def add_arguments(p: Any) -> None:
    """Add the inline-cosine subcommand arguments to ``p``."""
    p.add_argument(
        '--inputs', type=Path, required=True, help='directory of per-file JSON (see module doc)'
    )
    p.add_argument(
        '--min-p1',
        type=float,
        help='ge.migrated_vs_inline_min from parity_thresholds.json; '
        'exit 1 when the p1 raw cosine is below it',
    )
    p.add_argument('--out', type=Path, required=True)


def run(rn: Runner, stack: Stack, args: Any) -> int:
    """Compare migrated vectors with inline ones and fail when p1 is below ``--min-p1``."""
    files = sorted(args.inputs.glob('*.json'))[:MAX_FILES]
    if rn.dry_run:
        rn.note(
            f'would read {len(files)} files from {args.inputs}, fetch their v5 vectors from '
            f'{stack.container("opensearch")}, and write {args.out / "inline-cosine.json"}'
        )
        return 0
    v5 = {
        h['_source']['speaker_uuid']: h['_source']['embedding']
        for h in stack.scroll(rn, 'speakers_v5', ['speaker_uuid', 'embedding'])
        if h['_source'].get('speaker_uuid')
    }
    cosines = []
    for f in files:
        data = json.loads(f.read_text())
        for label, speaker in map_labels(data['stored'], data['engine']['turns']).items():
            if speaker in v5 and label in data['engine']['centroids']:
                cosines.append(cosine(v5[speaker], data['engine']['centroids'][label]))
    if not cosines:
        raise SystemExit('no speaker could be mapped and compared')
    result = stats(cosines) | {'files': len(files)}
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / 'inline-cosine.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result))
    return 1 if args.min_p1 is not None and result['p1'] < args.min_p1 else 0
