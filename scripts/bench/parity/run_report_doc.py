"""The numbers of a run report: per recording, per run, and the deltas between runs.

Everything is raw (fractions in [0, 1], seconds, MiB) and goes into ``report.json`` as is;
``run_sections.py`` formats it. A value that was not measured is ``None`` next to a written reason.
"""

from __future__ import annotations

import importlib.metadata
import statistics
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any

from parity import report
from parity.run_data import RunInput
from parity.run_scoring import SCORE_KEYS, ScoreSet, pooled, suppress_unlabelled_speakers

REPORT_SCHEMA = 'ot-run-report/v1'
FLAG_RATIO = 2.0
FLAG_MIN_POINTS = 0.05
FLAG_MIN_RECORDINGS = 3
SPEED_KEYS = ('rtfx', 'asr_rtfx', 'upload_to_done_s', 'queue_wait_s')


def _num(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _model(job: dict[str, Any], run: RunInput, rid: str) -> str | None:
    meta = run.hyps[rid].system_meta if rid in run.hyps else {}
    for source in (job, meta):
        for key in ('asr_model', 'whisper_model'):
            if source.get(key):
                return str(source[key])
    model = (run.summary or {}).get('model')
    return None if model in (None, '-') else str(model)


def _record(run: RunInput, rid: str, scores: ScoreSet) -> dict[str, Any]:
    job = run.jobs.get(rid, {})
    hyp = run.hyps.get(rid)
    if job:
        status = str(job.get('status') or 'unknown')
    else:
        status = 'hypothesis only' if hyp else 'no result'
    duration = _num(job.get('duration')) or (hyp.duration_s if hyp else None)
    stages = job.get('stages_ms') or {}
    return {
        'id': rid,
        'status': status,
        'model': _model(job, run, rid),
        'duration_s': duration,
        'labelled': rid in scores.dataset,
        'dataset': scores.dataset.get(rid),
        'stages_s': {k: v / 1000.0 for k, v in stages.items() if _num(v) is not None},
        **{k: _num(job.get(k)) for k in SPEED_KEYS},
        'scores': {},
        'score_n': {},
        'reasons': {},
        'flag': None,
    }


def _fill_scores(
    rec: dict[str, Any],
    scores: ScoreSet,
    dropped: dict[str, str],
    errors: dict[str, str],
    has_hyp: bool,
) -> None:
    """Per-metric value and, for every metric without one, the reason."""
    cells = scores.values.get(rec['id'], {})
    for key, (kind, _name) in SCORE_KEYS.items():
        cell = cells.get(key)
        rec['scores'][key] = None if cell is None else cell[0]
        rec['score_n'][key] = None if cell is None else cell[1]
        if cell is not None:
            continue
        if not has_hyp:
            why = f'no hypothesis (status: {rec["status"]})'
        elif not rec['labelled']:
            why = 'no reference for this recording'
        elif key in dropped:
            why = dropped[key]
        elif kind not in scores.kinds_found:
            why = errors.get(f'{kind}/{rec["dataset"]}', f'no {kind} score file for this run')
        else:
            why = 'the scorer reported no value for it'
        rec['reasons'][key] = why


def _flag(records: list[dict[str, Any]]) -> None:
    wers = [r['scores']['wer'] for r in records if r['scores'].get('wer') is not None]
    if len(wers) < FLAG_MIN_RECORDINGS:
        return
    median = statistics.median(wers)
    for rec in records:
        wer = rec['scores'].get('wer')
        if wer is None:
            continue
        high = wer > FLAG_RATIO * median and wer - median >= FLAG_MIN_POINTS
        rec['flag'] = 'high' if high else 'ok'


def _stats(values: list[float]) -> tuple[float | None, float | None]:
    return report.median(values), report.percentile(values, 95)


def _speed_summary(records: list[dict[str, Any]]) -> dict[str, float | None]:
    done = [r for r in records if r['status'] == 'completed']

    def col(key: str) -> list[float]:
        return [r[key] for r in done if r[key] is not None]

    rtfx_median, rtfx_p95 = _stats(col('rtfx'))
    return {
        'rtfx_median': rtfx_median,
        'rtfx_p95': rtfx_p95,
        'upload_to_done_median_s': report.median(col('upload_to_done_s')),
    }


def _stage_table(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seconds: dict[str, list[float]] = defaultdict(list)
    rtf: dict[str, list[float]] = defaultdict(list)
    for rec in records:
        for stage, value in rec['stages_s'].items():
            seconds[stage].append(value)
            if rec['duration_s']:
                rtf[stage].append(value / rec['duration_s'])
    grand = sum(sum(v) for v in seconds.values())
    return [
        {
            'stage': stage,
            'recordings': len(values),
            'total_s': sum(values),
            'median_s': statistics.median(values),
            'median_rtf': report.median(rtf[stage]),
            'share': sum(values) / grand if grand else None,
        }
        for stage, values in seconds.items()
    ]


def _not_measured(run: RunInput, records: list[dict[str, Any]]) -> list[str]:
    lines = list(run.problems)
    unlabelled = [r['id'] for r in records if not r['labelled'] and r['id'] in run.hyps]
    if unlabelled:
        lines.append(
            f'Accuracy not measured for {len(unlabelled)} recordings with no reference '
            f'({", ".join(unlabelled)}): speed only.'
        )
    grouped: dict[tuple[str, str], list[str]] = defaultdict(list)
    for rec in records:
        if not rec['labelled']:
            continue
        for key, why in rec['reasons'].items():
            grouped[(key, why)].append(rec['id'])
    for (key, why), ids in sorted(grouped.items()):
        lines.append(f'{key} not measured for {", ".join(ids)}: {why}.')
    if run.vram is None:
        lines.append('Peak VRAM: not measured (no usable vram.tsv in the run directory).')
    if run.summary is not None and not any(r['rtfx'] is not None for r in records):
        lines.append('RTFx and upload-to-done: not measured (run.json carries no timings).')
    return lines


def _pool(records: list[dict[str, Any]], key: str) -> float | None:
    cells = [
        (r['scores'][key], r['score_n'][key]) for r in records if r['scores'].get(key) is not None
    ]
    return pooled(cells) if cells else None


PAPER_DATASETS = ('ami', 'icsi')


def eligibility(datasets: set[str]) -> str:
    """The paper rule: only AMI and ICSI (CC BY 4.0) numbers may be published."""
    if datasets and datasets <= set(PAPER_DATASETS):
        return 'paper-eligible (AMI/ICSI only)'
    return 'local only \u2014 not paper-eligible'


def build_run(
    run: RunInput,
    scores: ScoreSet,
    errors: dict[str, str] | None = None,
    scorer_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The report numbers of ``run``: scores read from its score files, speed from ``run.json``."""
    errors = errors or {}
    dropped = suppress_unlabelled_speakers(scores, run.hyps)
    records = [_record(run, rid, scores) for rid in sorted(set(run.jobs) | set(run.hyps))]
    for rec in records:
        _fill_scores(rec, scores, dropped.get(rec['id'], {}), errors, rec['id'] in run.hyps)
    _flag(records)
    wers = [r['scores']['wer'] for r in records if r['scores'].get('wer') is not None]
    scored_rec = [r for r in records if r['scores'].get('wer') is not None]
    datasets = {r['dataset'] for r in scored_rec}
    summary = {
        'recordings': len(records),
        'completed': sum(r['status'] == 'completed' for r in records),
        'failures': None
        if run.summary is None
        else [
            {'id': r['id'], 'status': r['status']} for r in records if r['status'] != 'completed'
        ],
        'labelled': sum(r['labelled'] for r in records),
        'scored': len(scored_rec),
        'audio_hours_scored': sum(r['duration_s'] or 0.0 for r in scored_rec) / 3600.0,
        'wer_mean': statistics.fmean(wers) if wers else None,
        **{
            f'{key}_pooled' if key in ('wer', 'cpwer') else key: _pool(records, key)
            for key in SCORE_KEYS
        },
        **_speed_summary(records),
        'peak_vram_mib': run.vram.peak_mib if run.vram else None,
    }
    return {
        'label': run.label,
        'eligibility': eligibility({d for d in datasets if d}),
        'datasets': sorted(d for d in datasets if d),
        'scorer_options': scorer_options or scores.options,
        'summary': summary,
        'recordings': records,
        'stages': _stage_table(records),
        'vram': None
        if run.vram is None
        else {
            'peak_mib': run.vram.peak_mib,
            'first_mib': run.vram.first_mib,
            'samples': run.vram.samples,
        },
        'not_measured': _not_measured(run, records),
    }


# (summary key, kind): "points" metrics are fractions compared in percentage points, "rate" metrics
# are higher-is-faster, "time" metrics are lower-is-faster.
COMPARED = {
    'wer_mean': 'points',
    'wer_pooled': 'points',
    'wer_whisper': 'points',
    'cpwer_pooled': 'points',
    'der_025': 'points',
    'der_0': 'points',
    'jer': 'points',
    'der_025_seg': 'points',
    'der_0_seg': 'points',
    'rtfx_median': 'rate',
    'rtfx_p95': 'rate',
    'upload_to_done_median_s': 'time',
}


def delta(kind: str, base: float | None, other: float | None) -> dict[str, float | str] | None:
    """``other`` against ``base``: percentage points, or a speed ratio (> 1 is faster)."""
    if base is None or other is None:
        return None
    if kind == 'points':
        return {'kind': kind, 'points': (other - base) * 100.0}
    if not base or not other:
        return None
    ratio = other / base if kind == 'rate' else base / other
    return {'kind': kind, 'speed_ratio': ratio}


def compare(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every compared metric of every run after the first, against the first."""
    if len(runs) < 2:
        return []
    base = runs[0]
    return [
        {
            'metric': key,
            'base': base['label'],
            'other': other['label'],
            'delta': delta(kind, base['summary'][key], other['summary'][key]),
        }
        for other in runs[1:]
        for key, kind in COMPARED.items()
    ]


def _version(package: str) -> str:
    try:
        return importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return 'not installed'


def _git_commit(repo: Path) -> str | None:
    done = subprocess.run(
        ['git', '-C', str(repo), 'rev-parse', 'HEAD'], capture_output=True, text=True, check=False
    )
    return done.stdout.strip() or None if done.returncode == 0 else None


def build_method(repo: Path) -> dict[str, Any]:
    """Scorer versions and the code commit the report was made with."""
    return {
        'git_commit': _git_commit(repo),
        'versions': {p: _version(p) for p in ('meeteval', 'pyannote.metrics', 'transformers')},
    }


def build_report(runs: list[dict[str, Any]], method: dict[str, Any]) -> dict[str, Any]:
    """The whole ``ot-run-report/v1`` document (``report.json``)."""
    return {
        'schema': REPORT_SCHEMA,
        'method': method,
        'runs': runs,
        'comparison': compare(runs),
    }
