#!/usr/bin/env python3
r"""Compare a Rust model output with its Python oracle (the Rust pipeline design notes).

    python3 scripts/bench/model_parity/compare.py --target toxicity-en --oracle ORACLE_DIR --rust RUST_DIR \
        [--score-out SCORES.json] [--report-md REPORT.md]

The six comparison kinds work on plain Python data, so they are unit-tested without a model:

- ``scores``: per-item, per-label probabilities. Largest absolute difference, and the flags at each
  threshold; a flag that flips only for a score within the tie tolerance of that threshold is
  listed as a tie, not a failure.
- ``order``: rerank pools. Largest logit difference, and every pair the oracle separates by at least
  the gap tolerance must keep its order; swaps inside the gap are listed.
- ``cosine``: embedding rows. Smallest per-row cosine and whether the top-k neighbours of every
  query are identical.
- ``spans``: ``[entity, start, end, score, recognizer]`` rows per chunk. Identical span set after the
  threshold and score differences; a span present on one side only is a tie when its score is within
  the tolerance of the threshold.
- ``labels``: gender. Identical label per speaker and per-clip probability difference.
- ``exact``: structural equality; the first difference is printed with its path.

Exit codes: 0 every comparison passed, 1 a comparison failed, 2 input error. The score file is
``ot-parity-score/v1``, read by ``scripts/bench/parity_gate.py --family model`` against the ``mp.<target>.``
rules of ``docs/results/benchmark-corpus/parity_thresholds.json``.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

MAX_LISTED = 20  # failures and ties printed per comparison; the counts are always complete


def _result(kind: str, metrics: dict[str, float], failures: list[str], ties: list[str]) -> dict:
    return {
        'kind': kind,
        'ok': not failures,
        'metrics': metrics,
        'failures': failures[:MAX_LISTED],
        'failure_count': len(failures),
        'ties': ties[:MAX_LISTED],
        'tie_count': len(ties),
    }


def compare_scores(
    oracle: dict[str, dict[str, float] | None],
    rust: dict[str, dict[str, float] | None],
    *,
    abs_tol: float,
    thresholds: tuple[float, ...],
    tie_tol: float,
) -> dict:
    """Per-item label scores: ``{item: {label: p}}`` (``None`` for blank text) on both sides."""
    failures: list[str] = []
    ties: list[str] = []
    worst = 0.0
    flips = 0
    for item in sorted(oracle):
        if item not in rust:
            failures.append(f'{item}: missing from the Rust output')
            continue
        o, r = oracle[item], rust[item]
        if o is None or r is None:
            if (o is None) != (r is None):
                failures.append(f'{item}: blank on one side only')
            continue
        if set(o) != set(r):
            failures.append(f'{item}: labels differ {sorted(set(o) ^ set(r))}')
            continue
        for label in sorted(o):
            delta = abs(o[label] - r[label])
            worst = max(worst, delta)
            if delta > abs_tol:
                failures.append(f'{item}/{label}: |delta| {delta:.3g} > {abs_tol:g}')
            for t in thresholds:
                if (o[label] >= t) != (r[label] >= t):
                    if abs(o[label] - t) <= tie_tol:
                        ties.append(
                            f'{item}/{label}@{t}: oracle {o[label]:.6f} rust {r[label]:.6f}'
                        )
                    else:
                        flips += 1
                        failures.append(f'{item}/{label}@{t}: flag flips beyond the tie band')
    extra = sorted(set(rust) - set(oracle))
    failures += [f'{item}: not in the oracle output' for item in extra]
    metrics = {
        'items': float(len(oracle)),
        'max_abs_delta': worst,
        'flag_disagreements': float(flips),
        'missing_or_extra': float(len(extra) + sum(1 for i in oracle if i not in rust)),
    }
    return _result('scores', metrics, failures, ties)


def compare_order(
    oracle: dict[str, dict[str, float]],
    rust: dict[str, dict[str, float]],
    *,
    abs_tol: float,
    gap_tol: float,
) -> dict:
    """Rerank pools: ``{pool: {passage id: logit}}``."""
    failures: list[str] = []
    ties: list[str] = []
    worst = 0.0
    violations = 0
    identical = 0
    for pool in sorted(oracle):
        if pool not in rust or set(oracle[pool]) != set(rust[pool]):
            failures.append(f'{pool[:40]}: pool missing or its passages differ')
            continue
        o, r = oracle[pool], rust[pool]
        worst = max(worst, max(abs(o[k] - r[k]) for k in o))
        ranked = sorted(o, key=lambda k: (-o[k], k))
        if ranked == sorted(r, key=lambda k: (-r[k], k)):
            identical += 1
        for i, a in enumerate(ranked):
            for b in ranked[i + 1 :]:
                if r[a] > r[b]:
                    continue  # the oracle's order holds
                gap = o[a] - o[b]
                if gap >= gap_tol:
                    violations += 1
                    failures.append(f'{pool[:40]}: {a} and {b} swapped, oracle gap {gap:.3g}')
                else:
                    ties.append(f'{pool[:40]}: {a} and {b} swapped inside the gap {gap:.3g}')
    if worst > abs_tol:
        failures.append(f'max logit difference {worst:.3g} > {abs_tol:g}')
    metrics = {
        'pools': float(len(oracle)),
        'pools_identical_order': float(identical),
        'max_abs_delta': worst,
        'order_violations': float(violations),
    }
    return _result('order', metrics, failures, ties)


def compare_cosine(
    oracle: dict[str, Any],
    rust: dict[str, Any],
    *,
    min_cosine: float,
    neighbours: tuple[str, str, int] | None = None,
) -> dict:
    """Embedding matrices ``{name: [n, dim] array}``; ``neighbours = (queries, corpus, k)``."""
    import numpy as np

    failures: list[str] = []
    worst = 1.0
    below = 0
    for name in sorted(oracle):
        if name not in rust or oracle[name].shape != rust[name].shape:
            failures.append(f'{name}: missing or a different shape')
            continue
        o = oracle[name].astype('float64')
        r = rust[name].astype('float64')
        cos = (o * r).sum(1) / (np.linalg.norm(o, axis=1) * np.linalg.norm(r, axis=1))
        worst = min(worst, float(cos.min()))
        bad = np.nonzero(cos < min_cosine)[0]
        below += len(bad)
        failures += [f'{name}[{i}]: cosine {cos[i]:.6f} < {min_cosine}' for i in bad[:MAX_LISTED]]
    mismatched = 0
    if neighbours:
        queries, corpus, k = neighbours

        def top(side: dict[str, Any]) -> list[tuple[int, ...]]:
            q = side[queries].astype('float64')
            c = side[corpus].astype('float64')
            q /= np.linalg.norm(q, axis=1, keepdims=True)
            c /= np.linalg.norm(c, axis=1, keepdims=True)
            order = np.argsort(-(q @ c.T), axis=1, kind='stable')[:, :k]
            return [tuple(int(x) for x in row) for row in order]

        for i, (a, b) in enumerate(zip(top(oracle), top(rust), strict=True)):
            if set(a) != set(b):
                mismatched += 1
                failures.append(f'{queries}[{i}]: top-{k} neighbours differ')
    metrics = {
        'min_cosine': worst,
        'rows_below_cosine': float(below),
        'neighbour_mismatches': float(mismatched),
    }
    return _result('cosine', metrics, failures, [])


def _span_key(row: list[Any]) -> tuple[Any, ...]:
    return (row[0], row[1], row[2], row[4] if len(row) > 4 else None)


def compare_spans(
    oracle: dict[str, list[list[Any]]],
    rust: dict[str, list[list[Any]]],
    *,
    threshold: float,
    score_tol: float,
    tie_tol: float,
) -> dict:
    """``{chunk: [[entity, start, end, score, recognizer], ...]}`` after the score threshold."""
    failures: list[str] = []
    ties: list[str] = []
    worst = 0.0
    missing = extra = identical = 0
    for chunk in sorted(oracle):
        o = {_span_key(r): r[3] for r in oracle[chunk] if r[3] >= threshold}
        if chunk not in rust:
            failures.append(f'{chunk}: missing from the Rust output')
            continue
        r_ = {_span_key(r): r[3] for r in rust[chunk] if r[3] >= threshold}
        clean = True
        for key in sorted(o.keys() - r_.keys(), key=str):
            if abs(o[key] - threshold) <= tie_tol:
                ties.append(f'{chunk} {key}: oracle {o[key]:.6f} near the threshold')
            else:
                missing += 1
                clean = False
                failures.append(f'{chunk} {key}: not found by Rust (oracle score {o[key]:.6f})')
        for key in sorted(r_.keys() - o.keys(), key=str):
            if abs(r_[key] - threshold) <= tie_tol:
                ties.append(f'{chunk} {key}: rust {r_[key]:.6f} near the threshold')
            else:
                extra += 1
                clean = False
                failures.append(f'{chunk} {key}: found only by Rust (score {r_[key]:.6f})')
        for key in o.keys() & r_.keys():
            delta = abs(o[key] - r_[key])
            worst = max(worst, delta)
            if delta > score_tol:
                clean = False
                failures.append(f'{chunk} {key}: score delta {delta:.3g} > {score_tol:g}')
        identical += clean
    failures += [f'{c}: not in the oracle output' for c in sorted(set(rust) - set(oracle))]
    metrics = {
        'chunks': float(len(oracle)),
        'chunks_identical': float(identical),
        'missing_spans': float(missing),
        'extra_spans': float(extra),
        'max_score_delta': worst,
    }
    return _result('spans', metrics, failures, ties)


def compare_labels(
    oracle: dict[str, dict[str, Any]], rust: dict[str, dict[str, Any]], *, prob_tol: float
) -> dict:
    """Gender: ``{speaker: {'label': str, 'clips': [[p_female, p_male], ...]}}``."""
    failures: list[str] = []
    worst = 0.0
    wrong = 0
    for speaker in sorted(oracle):
        if speaker not in rust:
            failures.append(f'{speaker}: missing from the Rust output')
            continue
        o, r = oracle[speaker], rust[speaker]
        if o['label'] != r['label']:
            wrong += 1
            failures.append(f'{speaker}: label {r["label"]!r}, oracle {o["label"]!r}')
        if len(o['clips']) != len(r['clips']):
            failures.append(f'{speaker}: {len(r["clips"])} clips, oracle {len(o["clips"])}')
            continue
        for i, (a, b) in enumerate(zip(o['clips'], r['clips'], strict=True)):
            delta = max(abs(x - y) for x, y in zip(a, b, strict=True))
            worst = max(worst, delta)
            if delta > prob_tol:
                failures.append(f'{speaker} clip {i}: |dp| {delta:.3g} > {prob_tol:g}')
    metrics = {
        'speakers': float(len(oracle)),
        'label_mismatches': float(wrong),
        'max_prob_delta': worst,
    }
    return _result('labels', metrics, failures, [])


def _first_difference(a: Any, b: Any, path: str = '$') -> str | None:
    if type(a) is not type(b):
        return f'{path}: {type(a).__name__} vs {type(b).__name__}'
    if isinstance(a, dict):
        for key in sorted(set(a) | set(b), key=str):
            if key not in a or key not in b:
                return f'{path}.{key}: present on one side only'
            found = _first_difference(a[key], b[key], f'{path}.{key}')
            if found:
                return found
        return None
    if isinstance(a, list):
        for i, (x, y) in enumerate(zip(a, b, strict=False)):
            found = _first_difference(x, y, f'{path}[{i}]')
            if found:
                return found
        return f'{path}: length {len(a)} vs {len(b)}' if len(a) != len(b) else None
    return None if a == b else f'{path}: {a!r} vs {b!r}'


def compare_exact(oracle: Any, rust: Any) -> dict:
    """Structural equality; the first difference (with its path) is the one failure."""
    found = _first_difference(oracle, rust)
    return _result('exact', {'equal': 0.0 if found else 1.0}, [found] if found else [], [])


def score_file(target: str, results: list[dict]) -> dict:
    """``ot-parity-score/v1`` with every numeric metric of every comparison under its name."""
    metrics: dict[str, dict[str, float]] = {}
    for result in results:
        for name, value in result['metrics'].items():
            metrics[name] = {'value': value}
    return {
        'schema': 'ot-parity-score/v1',
        'target': target,
        'aggregate': {'metrics': metrics},
        'comparisons': [
            {k: v for k, v in r.items() if k != 'metrics'} | {'kind': r['kind']} for r in results
        ],
    }


def markdown(target: str, results: list[dict]) -> str:
    """Render the comparison results for ``target`` as a Markdown report."""
    lines = [f'# Model parity: `{target}`', '']
    for result in results:
        lines.append(f'## {result["kind"]}: {"pass" if result["ok"] else "FAIL"}')
        lines += [f'- {k}: {v:.6g}' for k, v in sorted(result['metrics'].items())]
        if result['failure_count']:
            lines += ['', f'Failures ({result["failure_count"]}, first {len(result["failures"])}):']
            lines += [f'- {f}' for f in result['failures']]
        if result['tie_count']:
            lines += ['', f'Ties listed, not failed ({result["tie_count"]}):']
            lines += [f'- {t}' for t in result['ties']]
        lines.append('')
    return '\n'.join(lines) + '\n'


def main() -> int:
    """Compare oracle and Rust outputs for one target and return the exit status."""
    import compare_targets

    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--target', required=True, choices=sorted(compare_targets.TARGETS))
    parser.add_argument('--oracle', type=Path, required=True, help='oracle output directory')
    parser.add_argument(
        '--rust', type=Path, required=True, help='Rust output directory (same layout)'
    )
    parser.add_argument('--score-out', type=Path, help='write the ot-parity-score/v1 file here')
    parser.add_argument('--report-md', type=Path, help='write the markdown report here')
    args = parser.parse_args()
    try:
        results = compare_targets.run(args.target, args.oracle, args.rust)
    except (OSError, KeyError, ValueError) as exc:
        print(f'compare: {exc}', file=sys.stderr)
        return 2
    if args.score_out:
        args.score_out.parent.mkdir(parents=True, exist_ok=True)
        args.score_out.write_text(json.dumps(score_file(args.target, results), indent=2) + '\n')
    report = markdown(args.target, results)
    if args.report_md:
        args.report_md.parent.mkdir(parents=True, exist_ok=True)
        args.report_md.write_text(report)
    print(report)
    return 0 if all(r['ok'] for r in results) else 1


if __name__ == '__main__':
    sys.exit(main())
