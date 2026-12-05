#!/usr/bin/env python3
"""Scrape an ot-engine ``/metrics`` page and turn two scrapes into ``eff.*`` efficiency values.

Two steps, so the first can run where the engine's port is reachable (inside its container, whose
metrics port is never published) and the second on the host:

    # inside the engine container; standard library only, no prometheus_client needed
    python3 engine_metrics_snapshot.py scrape --url http://127.0.0.1:PORT/metrics --out after.prom

    # on the host; counters are read as after minus before (no --before: the engine was
    # started for this run, so its counters began at zero)
    python3 scripts/engine_metrics_snapshot.py score --after after.prom [--before before.prom] \\
        --system <label> --out eff.json

``score`` writes one ``ot-parity-score/v1`` file (``kind`` ``eff``; see ``scripts/parity/report.py``)
that ``scripts/parity_gate.py`` reads like any other. Metric names are the engine's (plan section
2.5); per audio hour means per hour of ``ot_engine_decode_audio_seconds_total``:

* ``eff.h2d_bytes_per_audio_hour``, ``eff.d2h_bytes_per_audio_hour`` and one
  ``eff.h2d_<kind>_bytes_per_audio_hour`` / ``eff.d2h_<kind>_...`` per transfer kind seen;
* ``eff.pcie_copies_pinned``, ``_pageable``, ``_upstream``: copy counts by memory kind (always
  present, so "pageable is 0" is checkable);
* ``eff.decode_first_audio_s_mean`` and ``eff.decode_bytes_read_per_object_byte``;
* ``eff.stage_seconds_<stage>``: total engine seconds per stage.

A ratio whose denominator is 0 has ``value`` null, which the gate reads as an input error, never
a pass. Same inputs give byte-identical output. Exit 0 on success, 2 on bad input.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

SCORE_SCHEMA = 'ot-parity-score/v1'
DECIMALS = 6
_PCIE_MEMORY = ('pinned', 'pageable', 'upstream')
_SCRAPE_TIMEOUT_S = 10.0


class InputError(Exception):
    """Bad input: exit code 2."""


def scrape(url: str, timeout: float = _SCRAPE_TIMEOUT_S) -> str:
    """The text of ``url`` (a Prometheus text exposition)."""
    if not url.startswith(('http://', 'https://')):
        raise InputError(f'--url must be http(s), got {url!r}')
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.read().decode('utf-8')
    except (OSError, urllib.error.URLError) as exc:
        raise InputError(f'cannot scrape {url}: {exc}') from exc


Samples = dict[tuple[str, frozenset[tuple[str, str]]], float]


def parse(text: str) -> Samples:
    """Every sample of a text exposition, keyed by sample name and label set."""
    # Imported here: ``scrape`` runs in the engine container, which has no prometheus_client.
    from prometheus_client.parser import text_string_to_metric_families

    out: Samples = {}
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            out[(sample.name, frozenset(sample.labels.items()))] = float(sample.value)
    return out


def _sum(samples: Samples, name: str, **labels: str) -> float:
    want = set(labels.items())
    return sum(v for (n, lab), v in samples.items() if n == name and want <= lab)


def _delta(after: Samples, before: Samples, name: str, **labels: str) -> float:
    return _sum(after, name, **labels) - _sum(before, name, **labels)


def _label_values(samples: Samples, name: str, label: str) -> list[str]:
    return sorted({dict(lab)[label] for (n, lab) in samples if n == name and label in dict(lab)})


def _metric(value: float | None, n: int) -> dict[str, Any]:
    return {'value': None if value is None else round(value, DECIMALS) + 0.0, 'n': n}


def _ratio(numerator: float, denominator: float, n: int) -> dict[str, Any]:
    return _metric(
        numerator / denominator if denominator > 0 else None, n if denominator > 0 else 0
    )


def efficiency(after: Samples, before: Samples) -> dict[str, dict[str, Any]]:
    """The ``eff.*`` aggregate from two scrapes."""
    audio_s = _delta(after, before, 'ot_engine_decode_audio_seconds_total')
    hours = audio_s / 3600.0
    n_audio = int(audio_s)
    agg: dict[str, dict[str, Any]] = {}
    for direction in ('h2d', 'd2h'):
        name = f'ot_engine_{direction}_bytes_total'
        agg[f'eff.{direction}_bytes_per_audio_hour'] = _ratio(
            _delta(after, before, name), hours, n_audio
        )
        for kind in _label_values(after, name, 'kind'):
            agg[f'eff.{direction}_{kind}_bytes_per_audio_hour'] = _ratio(
                _delta(after, before, name, kind=kind), hours, n_audio
            )
    copies = 'ot_engine_pcie_copies_total'
    total_copies = int(_delta(after, before, copies))
    for memory in _PCIE_MEMORY:
        agg[f'eff.pcie_copies_{memory}'] = _metric(
            _delta(after, before, copies, memory=memory), total_copies
        )
    first = 'ot_engine_decode_first_audio_seconds'
    jobs = _delta(after, before, f'{first}_count')
    agg['eff.decode_first_audio_s_mean'] = _ratio(
        _delta(after, before, f'{first}_sum'), jobs, int(jobs)
    )
    object_bytes = _delta(after, before, 'ot_engine_decode_object_bytes_total')
    agg['eff.decode_bytes_read_per_object_byte'] = _ratio(
        _delta(after, before, 'ot_engine_decode_bytes_read_total'), object_bytes, int(object_bytes)
    )
    stage = 'ot_engine_stage_seconds'
    for name in _label_values(after, f'{stage}_sum', 'stage'):
        agg[f'eff.stage_seconds_{name}'] = _metric(
            _delta(after, before, f'{stage}_sum', stage=name),
            int(_delta(after, before, f'{stage}_count', stage=name)),
        )
    return agg


def score_document(system: str, aggregate: dict[str, dict[str, Any]]) -> str:
    """The canonical JSON text of the score file (sorted keys, no timestamps or host paths)."""
    doc = {
        'schema': SCORE_SCHEMA,
        'kind': 'eff',
        'system': system,
        'n_recordings': 0,
        'aggregate': aggregate,
        'recordings': {},
        'regions': {},
    }
    return json.dumps(doc, sort_keys=True, indent=2, ensure_ascii=False) + '\n'


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8')
    except OSError as exc:
        raise InputError(f'cannot read {path}: {exc}') from exc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='command', required=True)
    sc = sub.add_parser('scrape', help='fetch /metrics text (standard library only)')
    sc.add_argument('--url', required=True)
    sc.add_argument('--timeout', type=float, default=_SCRAPE_TIMEOUT_S)
    sc.add_argument('--out', type=Path, help='write here instead of stdout')
    so = sub.add_parser('score', help='turn two scrapes into an eff.* score file')
    so.add_argument('--after', type=Path, required=True)
    so.add_argument('--before', type=Path, help='default: counters began at zero')
    so.add_argument('--system', required=True)
    so.add_argument('--out', type=Path, required=True)
    args = ap.parse_args(argv)
    try:
        if args.command == 'scrape':
            text = scrape(args.url, args.timeout)
            if args.out:
                args.out.write_text(text, encoding='utf-8')
            else:
                sys.stdout.write(text)
            return 0
        after = parse(_read(args.after))
        before = parse(_read(args.before)) if args.before else {}
        args.out.write_text(
            score_document(args.system, efficiency(after, before)), encoding='utf-8'
        )
        return 0
    except (InputError, ValueError) as exc:
        print(f'engine_metrics_snapshot: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
