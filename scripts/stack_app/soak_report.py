"""The pass criteria of a soak, computed from a run directory and the app's own database.

Throughput, latency and stage real-time factors come from the pipeline timing tables
(``file_pipeline_timing``, ``pipeline_stage_record``) over the monitor's window; card and container
memory, health and restarts come from the monitor's ``samples.jsonl``. Trend checks compare the
median of the last hour with the second hour (the first is warm-up); a run shorter than two hours
cannot show a trend, so those checks are ``insufficient`` and the run does not pass. A window with
no timing rows fails: that is ``ENABLE_BENCHMARK_TIMING`` off, never an empty pass.
Exit codes: 0 pass, 1 fail, 2 insufficient.
"""

from __future__ import annotations

import json
import statistics
from pathlib import Path
from typing import Any

from . import soak_stats
from .soak_stats import HOUR_MS

HOUR_S = 3600.0
MIN_TREND_S = 2 * HOUR_S
RISE_LIMIT = 1.10
DROP_LIMIT = 0.90
COVERAGE_MIN = 0.95

PASS, FAIL, INSUFFICIENT = 'pass', 'fail', 'insufficient'
NO_TIMING = (
    'no pipeline timing rows in the window: the backend and the celery workers need '
    'ENABLE_BENCHMARK_TIMING=true (docs-site/docs/developer-guide/performance-testing.md); nothing here can be reported'
)


def load_samples(path: Path) -> list[dict[str, Any]]:
    """Every row of ``samples.jsonl`` in file order."""
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def load_explained(path: Path | None) -> dict[str, str]:
    """``file name<TAB>reason`` lines naming failed files the input explains."""
    if path is None:
        return {}
    pairs = (line.split('\t', 1) for line in path.read_text().splitlines() if line.strip())
    return {p[0]: (p[1] if len(p) > 1 else '') for p in pairs}


def _check(name: str, status: str, detail: str) -> dict[str, str]:
    return {'name': name, 'status': status, 'detail': detail}


def _window(rows: list[dict[str, Any]], lo: float, hi: float) -> list[dict[str, Any]]:
    return [r for r in rows if lo <= r['elapsed_s'] <= hi]


def _trend(name: str, second: list[float], last: list[float]) -> dict[str, str]:
    if not second or not last:
        return _check(name, FAIL, 'no data in a window')
    a, b = statistics.median(second), statistics.median(last)
    ratio = b / a if a else float('inf')
    status = FAIL if ratio > RISE_LIMIT else PASS
    return _check(
        name, status, f'second hour median {a:.1f}, last hour median {b:.1f} ({ratio:.3f}x)'
    )


def _sample_trends(samples: list[dict[str, Any]], end: float) -> list[dict[str, str]]:
    second = _window(samples, HOUR_S, MIN_TREND_S)
    last = _window(samples, end - HOUR_S, end)
    checks = [
        _trend(
            'VRAM',
            [r['vram_mib'] for r in second if r['vram_mib'] is not None],
            [r['vram_mib'] for r in last if r['vram_mib'] is not None],
        )
    ]
    names = sorted({n for r in samples for n in r.get('containers', {})})
    for n in names:
        checks.append(
            _trend(
                f'memory {n}',
                [r['containers'][n] for r in second if n in r.get('containers', {})],
                [r['containers'][n] for r in last if n in r.get('containers', {})],
            )
        )
    if not names:
        checks.append(_check('container memory', FAIL, 'no container samples'))
    return checks


def _throughput(data: dict[str, Any]) -> dict[str, str]:
    lo, hi = data['window_ms']
    second = soak_stats.audio_seconds(data['timing'], lo + HOUR_MS, lo + 2 * HOUR_MS)
    last = soak_stats.audio_seconds(data['timing'], hi - HOUR_MS, hi + 1)
    if second <= 0:
        return _check('throughput', FAIL, 'no audio completed in the second hour')
    ratio = last / second
    return _check(
        'throughput',
        FAIL if ratio < DROP_LIMIT else PASS,
        f'audio hours completed: second hour {second / 3600:.2f}, last hour {last / 3600:.2f} '
        f'({ratio:.3f}x)',
    )


def _timing_checks(data: dict[str, Any]) -> list[dict[str, str]]:
    ok = soak_stats.succeeded(data['timing'])
    if not data['timing']:
        return [_check('timing rows', FAIL, NO_TIMING)]
    checks = [_check('timing rows', PASS, f'{len(data["timing"])} rows, {len(ok)} succeeded')]
    completed = data['media_counts'].get('completed', 0)
    if completed and len(ok) < COVERAGE_MIN * completed:
        checks.append(
            _check(
                'timing coverage', FAIL, f'{len(ok)} timing rows for {completed} completed files'
            )
        )
    return checks


def _failed_jobs(data: dict[str, Any], explained: dict[str, str]) -> dict[str, str]:
    errored = [r for r in data['timing'] if r['error_ms'] is not None]
    bad = data['failures']
    unexplained = [f for f in bad if f['path'] not in explained]
    lines = [
        f'{f["path"]}: {f["status"]} {f["reason"]}'.rstrip()
        + (f' (explained: {explained[f["path"]]})' if f['path'] in explained else '')
        for f in bad
    ]
    count = len(bad)
    uncounted = max(0, len(errored) - count)
    detail = f'{count} failed files, {len(unexplained)} unexplained, {uncounted} more errored tasks'
    detail += ''.join(f'\n  - {x}' for x in lines)
    failed = bool(unexplained) or uncounted > 0
    return _check('failed jobs', FAIL if failed else PASS, detail)


def _health(samples: list[dict[str, Any]]) -> dict[str, str]:
    bad = [r for r in samples if not r.get('health_ok')]
    status = FAIL if bad or not samples else PASS
    return _check('healthz ready', status, f'{len(bad)} of {len(samples)} samples not ready')


def _restarts(samples: list[dict[str, Any]]) -> dict[str, str]:
    seen: dict[str, set[int]] = {}
    for r in samples:
        for name, count in r.get('restarts', {}).items():
            seen.setdefault(name, set()).add(count)
    if not seen:
        return _check('restarts', FAIL, 'no RestartCount samples')
    moved = sorted(n for n, v in seen.items() if len(v) > 1)
    detail = f'changed: {", ".join(moved)}' if moved else f'{len(seen)} containers, all unchanged'
    return _check('restarts', FAIL if moved else PASS, detail)


def evaluate(
    samples: list[dict[str, Any]], data: dict[str, Any], explained: dict[str, str]
) -> dict[str, Any]:
    """The checks, the database tables and the verdict (``pass``, ``fail`` or ``insufficient``)."""
    lo, hi = data['window_ms']
    duration = (hi - lo) / 1000
    end = max((r['elapsed_s'] for r in samples), default=0.0)
    checks = _timing_checks(data)
    checks += [_failed_jobs(data, explained), _health(samples), _restarts(samples)]
    if duration >= MIN_TREND_S and end >= MIN_TREND_S:
        checks += _sample_trends(samples, end)
        checks.append(
            _throughput(data) if data['timing'] else _check('throughput', FAIL, NO_TIMING)
        )
    else:
        why = f'not enough duration for trend ({duration / 60:.0f} min of the {MIN_TREND_S / 60:.0f} needed)'
        checks += [_check(n, INSUFFICIENT, why) for n in ('VRAM', 'container memory', 'throughput')]
    states = {c['status'] for c in checks}
    verdict = FAIL if FAIL in states else INSUFFICIENT if INSUFFICIENT in states else PASS
    return {
        'verdict': verdict,
        'duration_s': duration,
        'checks': checks,
        'hours': soak_stats.per_hour(data) if data['timing'] else [],
        'stages': soak_stats.stage_rtf(data),
        'stage_table': data.get('stage_table', True),
    }


def _f(value: float | None, digits: int = 1) -> str:
    return '-' if value is None else f'{value:.{digits}f}'


def render(label: str, result: dict[str, Any]) -> str:
    """The markdown of ``report.md``."""
    lines = [
        f'# Soak report: {label}',
        '',
        f'Verdict: **{result["verdict"].upper()}** over {result["duration_s"] / 3600:.2f} h',
        '',
        '| Check | Result | Detail |',
        '|---|---|---|',
    ]
    for c in result['checks']:
        first, *rest = c['detail'].split('\n')
        lines.append(f'| {c["name"]} | {c["status"]} | {first} |')
        lines += [f'|  |  | {extra.strip()} |' for extra in rest]
    if result['hours']:
        lines += [
            '',
            '## Per hour (from file_pipeline_timing; seconds)',
            '',
            '| Hour | Files | Failed | Audio h | End-to-end p50 / p95 / max | Perceived p50 / p95 | Indexed p50 / p95 |',
            '|---|---|---|---|---|---|---|',
        ]
        for h in result['hours']:
            e, p, i = h['end_to_end'], h['perceived'], h['indexed']
            lines.append(
                f'| {h["hour"]} | {h["files"]} | {h["failed"]} | {h["audio_h"]} '
                f'| {_f(e["p50"])} / {_f(e["p95"])} / {_f(e["max"])} '
                f'| {_f(p["p50"])} / {_f(p["p95"])} | {_f(i["p50"])} / {_f(i["p95"])} |'
            )
    if not result['stage_table']:
        lines += [
            '',
            'Stage real-time factor: not measured (this release has no pipeline_stage_record table).',
        ]
    elif result['stages']:
        lines += [
            '',
            '## Stage real-time factor (from pipeline_stage_record; audio s / stage s)',
            '',
            '| Stage | Runs | Failed | RTF p50 | RTF p95 |',
            '|---|---|---|---|---|',
        ]
        lines += [
            f'| {n} | {s["runs"]} | {s["failed"]} | {_f(s["p50"])} | {_f(s["p95"])} |'
            for n, s in result['stages'].items()
        ]
    return '\n'.join(lines) + '\n'


def report(run_dir: Path, data: dict[str, Any], explained_file: Path | None = None) -> int:
    """Write ``report.md`` in ``run_dir`` from the window's database ``data``; the exit code."""
    samples = load_samples(run_dir / 'samples.jsonl')
    meta = json.loads((run_dir / 'monitor.json').read_text())
    result = evaluate(samples, data, load_explained(explained_file))
    (run_dir / 'report.md').write_text(render(meta.get('label', run_dir.name), result))
    return {PASS: 0, FAIL: 1, INSUFFICIENT: 2}[result['verdict']]
