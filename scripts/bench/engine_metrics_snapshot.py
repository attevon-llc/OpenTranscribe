#!/usr/bin/env python3
r"""Scrape an ot-engine ``/metrics`` page and turn two scrapes into ``eff.*`` efficiency values.

Two steps, so the first can run where the engine's port is reachable (inside its container, whose
metrics port is never published) and the second on the host:

    # inside the engine container; standard library only, no prometheus_client needed
    python3 engine_metrics_snapshot.py scrape --url http://127.0.0.1:PORT/metrics --out after.prom

    # inside the engine container, for the length of the run: the peak of each VRAM gauge
    python3 engine_metrics_snapshot.py watch --url http://127.0.0.1:PORT/metrics \
        --interval 5 --duration 1800 --out peaks.json

    # on the host; counters are read as after minus before (no --before: the engine was
    # started for this run, so its counters began at zero). --gpu names the card the run used
    # (nvidia-smi / PCI order) or --cpu-only says there was none; the card's name and PCI bus id
    # and the commit are written into the file.
    python3 scripts/bench/engine_metrics_snapshot.py score --after after.prom [--before before.prom] \
        [--vram-peaks peaks.json] --gpu 1 --system <label> --out eff.json

``score`` writes one ``ot-parity-score/v1`` file (``kind`` ``eff``; see ``scripts/bench/parity/report.py``)
that ``scripts/bench/parity_gate.py`` reads like any other. Metric names are the engine's (plan section
2.5); per audio hour means per hour of ``ot_engine_decode_audio_seconds_total``:

* ``eff.h2d_bytes_per_audio_hour``, ``eff.d2h_bytes_per_audio_hour`` and one
  ``eff.h2d_<kind>_bytes_per_audio_hour`` / ``eff.d2h_<kind>_...`` per transfer kind seen;
* ``eff.pcie_copies_pinned``, ``_pageable``, ``_upstream``: copy counts by memory kind (always
  present, so "pageable is 0" is checkable);
* ``eff.decode_first_audio_s_mean`` and ``eff.decode_bytes_read_per_object_byte``;
* ``eff.stage_seconds_<stage>``: total engine seconds per stage;
* ``eff.decode_wall_s_per_audio_hour``: CPU front-end (decode) wall seconds per audio hour;
* ``eff.batch_size_mean.<model>.<op>``: mean batch size per model and operation;
* ``eff.queue_p95_s.<model>``: 95th percentile of the time a request queued, per model, from the
  histogram buckets (``histogram_quantile`` semantics, all classes pooled);
* ``eff.vram_peak_bytes_<kind>``: the highest value of each ``ot_engine_vram_bytes{kind}`` gauge
  over the ``after`` scrape and every sample in ``--vram-peaks``.

Format: Prometheus text exposition,
https://prometheus.io/docs/instrumenting/exposition_formats/ ; parsed with
``prometheus_client.parser``. The ``score`` output also carries a ``run`` block (commit, GPU name,
PCI bus id, ``CUDA_DEVICE_ORDER``) from ``scripts/bench/bench_identity.py``.

A ratio whose denominator is 0 has ``value`` null, which the gate reads as an input error, never
a pass. Same inputs give byte-identical output. Exit 0 on success, 2 on bad input.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, cast

SCORE_SCHEMA = 'ot-parity-score/v1'
DECIMALS = 6
_PCIE_MEMORY = ('pinned', 'pageable', 'upstream')
_SCRAPE_TIMEOUT_S = 10.0
_VRAM_FAMILY = 'ot_engine_vram_bytes'
_WATCH_MAX_S = 6 * 3600  # every wait is bounded
_QUEUE_QUANTILE = 0.95


class InputError(Exception):
    """Bad input: exit code 2."""


# build_opener's defaults include file: and ftp: handlers; only http(s) is wanted here.
_HTTP_OPENER = urllib.request.OpenerDirector()
_HTTP_OPENER.add_handler(urllib.request.HTTPHandler())
_HTTP_OPENER.add_handler(urllib.request.HTTPSHandler())
_HTTP_OPENER.add_handler(urllib.request.HTTPDefaultErrorHandler())
_HTTP_OPENER.add_handler(urllib.request.HTTPErrorProcessor())


def scrape(url: str, timeout: float = _SCRAPE_TIMEOUT_S) -> str:
    """The text of ``url`` (a Prometheus text exposition)."""
    if not url.startswith(('http://', 'https://')):
        raise InputError(f'--url must be http(s), got {url!r}')
    try:
        with _HTTP_OPENER.open(url, timeout=timeout) as resp:
            return cast(str, resp.read().decode('utf-8'))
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


def histogram_quantile(q: float, buckets: dict[float, float]) -> float | None:
    """The ``q`` quantile of cumulative ``le -> count`` buckets, as Prometheus' histogram_quantile.

    Linear interpolation inside the bucket the rank falls in; a rank in the ``+Inf`` bucket
    returns the highest finite bound; no observations return ``None``.
    """
    bounds = sorted(buckets)
    if not bounds or buckets[bounds[-1]] <= 0:
        return None
    rank = q * buckets[bounds[-1]]
    prev_bound, prev_count = 0.0, 0.0
    for bound in bounds:
        count = buckets[bound]
        if count >= rank:
            if bound == float('inf'):
                finite = [b for b in bounds if b != float('inf')]
                return finite[-1] if finite else None
            if count == prev_count:
                return bound
            return prev_bound + (bound - prev_bound) * (rank - prev_count) / (count - prev_count)
        prev_bound, prev_count = bound, count
    return None


def _bucket_deltas(after: Samples, before: Samples, name: str, group: str) -> dict[str, dict]:
    """``group label value -> {le: delta count}`` of ``<name>_bucket``, other labels pooled."""
    out: dict[str, dict[float, float]] = {}
    for (n, lab), value in after.items():
        if n != f'{name}_bucket':
            continue
        labels = dict(lab)
        le = float(labels['le'])
        prior = before.get((n, lab), 0.0)
        bucket = out.setdefault(labels.get(group, ''), {})
        bucket[le] = bucket.get(le, 0.0) + value - prior
    return out


def batching(after: Samples, before: Samples) -> dict[str, dict[str, Any]]:
    """Mean batch size per model and operation, and queue p95 per model."""
    agg: dict[str, dict[str, Any]] = {}
    size = 'ot_engine_model_batch_size'
    pairs = sorted(
        {
            (dict(lab).get('model', ''), dict(lab).get('op', ''))
            for (n, lab) in after
            if n == f'{size}_count'
        }
    )
    for model, op in pairs:
        n = _delta(after, before, f'{size}_count', model=model, op=op)
        agg[f'eff.batch_size_mean.{model}.{op}'] = _ratio(
            _delta(after, before, f'{size}_sum', model=model, op=op), n, int(n)
        )
    queue = 'ot_engine_model_queue_seconds'
    for model, buckets in sorted(_bucket_deltas(after, before, queue, 'model').items()):
        n = _delta(after, before, f'{queue}_count', model=model)
        agg[f'eff.queue_p95_s.{model}'] = _metric(
            histogram_quantile(_QUEUE_QUANTILE, buckets), int(n)
        )
    return agg


def vram_peaks(after: Samples, samples: list[Samples]) -> dict[str, dict[str, Any]]:
    """The highest value of each ``ot_engine_vram_bytes{kind}`` gauge over every scrape given."""
    peaks: dict[str, float] = {}
    for scrape_ in [after, *samples]:
        for (n, lab), value in scrape_.items():
            if n == _VRAM_FAMILY and 'kind' in dict(lab):
                kind = dict(lab)['kind']
                peaks[kind] = max(peaks.get(kind, value), value)
    n_samples = 1 + len(samples)
    return {f'eff.vram_peak_bytes_{k}': _metric(v, n_samples) for k, v in sorted(peaks.items())}


def watch(url: str, interval_s: float, duration_s: float, timeout: float = _SCRAPE_TIMEOUT_S):
    """Scrape ``url`` every ``interval_s`` for ``duration_s``; keep only the VRAM gauge lines.

    Standard library only, for the engine container. The kept text is parsed on the host with
    ``prometheus_client``; nothing here interprets a sample.
    """
    if not 0 < duration_s <= _WATCH_MAX_S or interval_s <= 0:
        raise InputError(f'--duration must be in (0, {_WATCH_MAX_S}] and --interval positive')
    deadline = time.monotonic() + duration_s
    scrapes: list[str] = []
    while True:
        text = scrape(url, timeout)
        scrapes.append('\n'.join(ln for ln in text.splitlines() if _VRAM_FAMILY in ln) + '\n')
        if time.monotonic() + interval_s >= deadline:
            return {'schema': 'ot-engine-vram-watch/v1', 'scrapes': scrapes}
        time.sleep(interval_s)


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
        _delta(after, before, 'ot_engine_decode_read_bytes_total'), object_bytes, int(object_bytes)
    )
    agg['eff.decode_wall_s_per_audio_hour'] = _ratio(
        _delta(after, before, 'ot_engine_decode_wall_seconds_total'), hours, n_audio
    )
    agg.update(batching(after, before))
    stage = 'ot_engine_stage_seconds'
    for name in _label_values(after, f'{stage}_sum', 'stage'):
        agg[f'eff.stage_seconds_{name}'] = _metric(
            _delta(after, before, f'{stage}_sum', stage=name),
            int(_delta(after, before, f'{stage}_count', stage=name)),
        )
    return agg


def score_document(
    system: str, aggregate: dict[str, dict[str, Any]], run: dict[str, Any] | None = None
) -> str:
    """The canonical JSON text of the score file (sorted keys, no timestamps or host paths)."""
    doc = {
        'schema': SCORE_SCHEMA,
        'kind': 'eff',
        'system': system,
        'n_recordings': 0,
        'aggregate': aggregate,
        'run': run or {},
        'recordings': {},
        'regions': {},
    }
    return json.dumps(doc, sort_keys=True, indent=2, ensure_ascii=False) + '\n'


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8')
    except OSError as exc:
        raise InputError(f'cannot read {path}: {exc}') from exc


def _identity(args: argparse.Namespace) -> dict[str, Any]:
    """The run block: commit, card name and PCI bus id (host side; the card is queried here)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import bench_identity
    finally:
        sys.path.remove(str(Path(__file__).resolve().parent))
    try:
        return cast(
            dict[str, Any], bench_identity.run_identity(None if args.cpu_only else args.gpu)
        )
    except bench_identity.IdentityError as exc:
        raise InputError(str(exc)) from exc


def _score(args: argparse.Namespace) -> int:
    after = parse(_read(args.after))
    before = parse(_read(args.before)) if args.before else {}
    agg = efficiency(after, before)
    peaks = json.loads(_read(args.vram_peaks))['scrapes'] if args.vram_peaks else []
    agg.update(vram_peaks(after, [parse(text) for text in peaks]))
    args.out.write_text(score_document(args.system, agg, _identity(args)), encoding='utf-8')
    return 0


def main(argv: list[str] | None = None) -> int:
    """Dispatch the ``scrape`` or ``watch`` subcommand and return the exit code."""
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='command', required=True)
    sc = sub.add_parser('scrape', help='fetch /metrics text (standard library only)')
    sc.add_argument('--url', required=True)
    sc.add_argument('--timeout', type=float, default=_SCRAPE_TIMEOUT_S)
    sc.add_argument('--out', type=Path, help='write here instead of stdout')
    wa = sub.add_parser('watch', help='sample the VRAM gauges for a bounded time (stdlib only)')
    wa.add_argument('--url', required=True)
    wa.add_argument('--interval', type=float, default=5.0)
    wa.add_argument('--duration', type=float, required=True, help='seconds, at most 6 h')
    wa.add_argument('--out', type=Path, help='write here instead of stdout')
    so = sub.add_parser('score', help='turn two scrapes into an eff.* score file')
    so.add_argument('--after', type=Path, required=True)
    so.add_argument('--before', type=Path, help='default: counters began at zero')
    so.add_argument('--vram-peaks', type=Path, help='the file `watch` wrote during the run')
    card = so.add_mutually_exclusive_group(required=True)
    card.add_argument('--gpu', type=int, help='GPU the run used (nvidia-smi / PCI order index)')
    card.add_argument('--cpu-only', action='store_true', help='the run used no GPU')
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
        if args.command == 'watch':
            text = json.dumps(watch(args.url, args.interval, args.duration)) + '\n'
            if args.out:
                args.out.write_text(text, encoding='utf-8')
            else:
                sys.stdout.write(text)
            return 0
        return _score(args)
    except (InputError, ValueError) as exc:
        print(f'engine_metrics_snapshot: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
