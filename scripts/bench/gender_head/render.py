"""Run records: per-pair rows, the reliability table and the committed aggregate (json + md)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import numpy as np

from gender_head import metrics
from gender_head.evaluate import PairResult


def pair_row(result: PairResult) -> dict[str, Any]:
    """Return the JSON-ready row for one scored speaker."""
    return {
        'recording': result.recording,
        'ref_speaker': result.ref_speaker,
        'participant': result.participant,
        'sex': result.sex,
        'label': result.label,
        'p_male': round(result.p_male, 6),
        'speech_s': result.speech_s,
    }


def reliability_rows(results: list[PairResult]) -> list[dict[str, Any]]:
    """Return reliability-table rows of confidence against correctness for ``results``."""
    conf = np.array([r.confidence for r in results])
    right = np.array([r.argmax == r.sex for r in results])
    return cast(list[dict[str, Any]], metrics.reliability(conf, right))


def markdown(doc: dict[str, Any], date: str) -> str:
    """Render the aggregate results document as a Markdown report dated ``date``."""
    lines = [
        f'# SX-1 gender head, {date}',
        '',
        'Aggregates only (no vectors, labels or per-speaker rows). Gate with '
        '`scripts/bench/parity_gate.py --family model --key-prefix sx1.`.',
        '',
        '| metric | value | n |',
        '|---|---|---|',
    ]
    for name, m in sorted(doc['aggregate'].items()):
        value = m['value']
        shown = f'{value:.6g}' if isinstance(value, float) else str(value)
        lines.append(f'| `{name}` | {shown} | {m["n"]} |')
    lines += ['', '## Pending', '', *[f'- {p}' for p in doc['detail']['pending']]]
    if doc['detail'].get('assumed_same_space'):
        lines += [
            '',
            'Keys assumed to be in the head space: '
            + ', '.join(doc['detail']['assumed_same_space']),
        ]
    return '\n'.join(lines) + '\n'


def write_aggregate(directory: Path, date: str, doc: dict[str, Any]) -> None:
    """``<date>.json`` (scores plus detail without per-speaker rows) and ``<date>.md``."""
    directory.mkdir(parents=True, exist_ok=True)
    slim = {k: v for k, v in doc.items() if k != 'recordings'}
    slim['detail'] = {k: v for k, v in doc['detail'].items() if k != 'baseline3'}
    (directory / f'{date}.json').write_text(
        json.dumps(slim, indent=2, sort_keys=True) + '\n', encoding='utf-8'
    )
    (directory / f'{date}.md').write_text(markdown(doc, date), encoding='utf-8')
