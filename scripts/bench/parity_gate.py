#!/usr/bin/env python3
r"""Regression gate: compare an ``ot-parity-score/v1`` file with the committed baseline.

Tolerances live in ``docs/results/benchmark-corpus/parity_thresholds.json`` (the single home). Each rule
names a ``metric`` read from the score file's ``aggregate``, a ``direction``, and either
``max_delta_abs`` (allowed move in the bad direction against the ``baseline`` file#metric), an
absolute ``bound``, or both. A metric absent from the scores, an unreadable baseline, an unknown
schema or a family with no rules is an input error, never a pass.

Usage::

    python3 scripts/bench/parity_gate.py --scores SCORES.json \
        --thresholds docs/results/benchmark-corpus/parity_thresholds.json --family whisper [--report OUT.md]

``--live-report LIVE.json`` gates an ``ot-live-latency/v1`` file (``scripts/bench/score_live_latency.py``) against
the ``live.*`` rules instead: it is ``--scores`` with that schema and ``--family live``. Its
``aggregate`` is read the same way; a ``live.*`` rule whose metric the run did not measure is an input
error, so gate a run with the ``--key-prefix`` of the rows it measured (``live.streaming.``).

Without ``--key-prefix`` the rules gated are those of the family whose key starts ``<family>.``.
Groups of rules that share a family under another key prefix (the native Whisper rows are
``wn.<set>.<mode>.<metric>``, family ``whisper``) are gated by naming that prefix:
``--key-prefix wn.ami_test16.beam5.``. The per-model Rust-versus-oracle rows are ``mp.<target>.<metric>``,
family ``model``: ``--family model --key-prefix mp.toxicity-en.``. The speaker-bank rows are
``bank.b3.<metric>`` (family ``diar``) and ``cluster.b3.<metric>`` (family ``cluster``, scored by
``scripts/bench/score_cluster_parity.py``). A prefix that selects nothing is an input error.

Exit codes: 0 pass, 1 regression, 2 input or schema error.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCORE_SCHEMA = 'ot-parity-score/v1'
LIVE_SCHEMA = 'ot-live-latency/v1'
THRESHOLD_SCHEMA = 'ot-parity-thresholds/v1'
# The families the thresholds file may name; ``--family`` accepts only these, and
# ``test_parity_corpora`` checks every rule's family against this tuple.
FAMILIES = (
    'whisper',
    'parakeet',
    'diar',
    'light',
    'fairness',
    'lid',
    'rss',
    'cancel',
    'reattach',
    'model',
    'voiceprint',
    'cluster',
    'live',
)
_EPS = 1e-9  # float slack so a move of exactly the allowance passes


class InputError(Exception):
    """Bad input: exit code 2."""


@dataclass(frozen=True)
class Row:
    """One gated metric: its value, baseline, delta, allowance and verdict."""

    key: str
    value: float
    baseline: float | None
    delta: float | None
    allowed: str
    ok: bool


def _load(path: Path, schema: str) -> dict:
    try:
        doc: dict = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise InputError(f'cannot read {path}: {exc}') from exc
    if doc.get('schema') != schema:
        raise InputError(f'{path}: schema {doc.get("schema")!r}, expected {schema!r}')
    return doc


def _metric(scores: dict, name: str, where: str) -> float:
    agg = scores.get('aggregate', {})
    agg = agg.get('metrics', agg)
    try:
        return float(agg[name]['value'])
    except (KeyError, TypeError, ValueError) as exc:
        raise InputError(f'{where}: no aggregate metric {name!r} with a value') from exc


def _baseline(ref: str, metric: str) -> float:
    path_text, _, key = ref.partition('#')
    path = Path(path_text)
    path = path if path.is_absolute() else REPO / path
    return _metric(_load(path, SCORE_SCHEMA), key or metric, str(path))


def _evaluate(key: str, rule: dict, scores: dict) -> Row:
    metric = rule.get('metric', key)
    lower = rule['direction'] == 'lower_is_better'
    if rule['direction'] not in ('lower_is_better', 'higher_is_better'):
        raise InputError(f'{key}: unknown direction {rule["direction"]!r}')
    if 'max_delta_abs' not in rule and 'bound' not in rule:
        raise InputError(f'{key}: needs max_delta_abs or bound')
    value = _metric(scores, metric, 'scores')
    base = delta = None
    ok = True
    allowed = []
    if 'max_delta_abs' in rule:
        base = _baseline(rule['baseline'], metric) if 'baseline' in rule else None
        if base is None:
            raise InputError(f'{key}: max_delta_abs needs a baseline')
        delta = value - base
        ok &= (delta if lower else -delta) <= rule['max_delta_abs'] + _EPS
        allowed.append(f'{"+" if lower else "-"}{rule["max_delta_abs"]:g}')
    if 'bound' in rule:
        ok &= value <= rule['bound'] + _EPS if lower else value >= rule['bound'] - _EPS
        allowed.append(f'{"<=" if lower else ">="} {rule["bound"]:g}')
    return Row(key, value, base, delta, ' and '.join(allowed), bool(ok))


def _table(rows: list[Row], family: str, prefix: str | None) -> str:
    def fmt(x: float | None) -> str:
        return '-' if x is None else f'{x:.6g}'

    lines = [
        f'Parity gate, family `{family}`' + (f', rules `{prefix}*`' if prefix else ''),
        '',
        '| metric | baseline | value | delta | allowed | result |',
        '|---|---|---|---|---|---|',
    ]
    for r in rows:
        name = r.key.removeprefix(f'{family}.') if not prefix else r.key.removeprefix(prefix)
        lines.append(
            f'| {name} | {fmt(r.baseline)} | {fmt(r.value)} | {fmt(r.delta)} | {r.allowed} '
            f'| {"pass" if r.ok else "FAIL"} |'
        )
    return '\n'.join(lines) + '\n'


def run(
    scores_path: Path,
    thresholds_path: Path,
    family: str,
    prefix: str | None = None,
    scores_schema: str = SCORE_SCHEMA,
) -> tuple[int, str]:
    """Return ``(exit_code, markdown)``; raises InputError on bad input."""
    scores = _load(scores_path, scores_schema)
    rules = _load(thresholds_path, THRESHOLD_SCHEMA)['metrics']
    wanted = prefix or f'{family}.'
    selected = {
        k: v for k, v in rules.items() if v.get('family') == family and k.startswith(wanted)
    }
    if not selected:
        raise InputError(f'no thresholds for family {family!r} with keys starting {wanted!r}')
    rows = [_evaluate(k, v, scores) for k, v in sorted(selected.items())]
    return (0 if all(r.ok for r in rows) else 1), _table(rows, family, prefix)


def main() -> int:
    """Check the scores against the thresholds and return a non-zero code on failure."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--scores', type=Path)
    source.add_argument('--live-report', type=Path, help='an ot-live-latency/v1 file (family live)')
    parser.add_argument('--thresholds', type=Path, required=True)
    parser.add_argument('--family', choices=FAMILIES, help='required with --scores')
    parser.add_argument('--key-prefix', help='gate only the family rules whose key starts so')
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    if args.live_report:
        scores, family, schema = args.live_report, 'live', LIVE_SCHEMA
    elif args.family:
        scores, family, schema = args.scores, args.family, SCORE_SCHEMA
    else:
        parser.error('--family is required with --scores')
    try:
        code, table = run(scores, args.thresholds, family, args.key_prefix, schema)
    except InputError as exc:
        print(f'parity_gate: {exc}', file=sys.stderr)
        return 2
    print(table, end='')
    if args.report:
        args.report.write_text(table)
    return code


if __name__ == '__main__':
    sys.exit(main())
