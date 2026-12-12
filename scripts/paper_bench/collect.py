"""Turn the committed score files and run files into ``ot-paper-stats/v1`` (plan sections 5.4 and 8).

Reads only the result files (``scores_<system>_<set>_<dataset>_<kind>.json`` of the parity scorers and
the ``run-*.json`` of ``schema.py``), never raw audio or transcripts. Accuracy rows are pooled ratios of
sums over recordings with BCa bootstrap CIs; claims against the pre-registered margins are
equivalence tests (TOST) with a Holm-adjusted permutation p for "better"; speed is the hierarchical
bootstrap of the pooled wall-time ratio; identity is the share of equal result hashes.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Container, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from paper_bench import stats
from paper_bench.schema import RunDoc, load_run
from paper_bench.systems import STATS_LEGS

#: Metrics pooled per score kind: (metric key, lower_is_better).
METRICS: dict[str, dict[str, bool]] = {
    'asr': {
        'wer': True,
        'cpwer': True,
        'wser': True,
        'wer_whisper': True,
        'pct_start_within_100ms': False,
    },
    'diar_words': {'der_collar_0.25': True, 'der_collar_0': True, 'jer': True},
    'diar_rttm': {'der_collar_0.25': True, 'der_collar_0': True, 'jer': True},
}
#: Pre-registered equivalence margins: (parity_thresholds.json key or None, margin). Where the
#: thresholds file has no row the plan's own number (section 1, H2) is the source.
MARGINS: dict[tuple[str, str], tuple[str | None, float]] = {
    ('asr', 'wer'): ('whisper.wer', 0.003),
    ('asr', 'cpwer'): (None, 0.005),
    ('diar_words', 'der_collar_0.25'): ('diar.der_collar_0.25', 0.005),
    ('diar_words', 'der_collar_0'): (None, 0.005),
    ('diar_words', 'jer'): ('diar.jer', 0.005),
}
POOLS = {'ami': ('ami',), 'icsi': ('icsi',), 'meetings': ('ami', 'icsi')}
COMPARISONS = (('C', 'B'), ('C', 'B-fp16'), ('B-fp16', 'B'), ('B', 'A'))
SPEED_PAIRS = (('B', 'C'), ('A', 'C'), ('B-fp16', 'C'), ('B', 'B-fp16'))
HOLM_ALPHA = 0.05
LOAD1_FLAG = 12.0


def _leg_of(path: Path, docs_root: Path) -> str:
    """The leg directory (first component below ``docs_root``) a result file sits in."""
    return path.relative_to(docs_root).parts[0]


def dataset_of(path: Path) -> tuple[str, str, str, str]:
    """``scores_<system>_<set>_<dataset>_<kind>.json`` to ``(system, set, dataset, kind)``."""
    stem = path.stem.removeprefix('scores_')
    for kind in sorted(METRICS, key=len, reverse=True):
        if stem.endswith(f'_{kind}'):
            head = stem[: -len(kind) - 1]
            break
    else:
        raise ValueError(f'{path.name}: unknown score kind')
    system, _, rest = head.partition('_')
    dataset = rest.rsplit('_', 1)[-1]
    return system, rest[: -len(dataset) - 1], dataset, kind


def load_scores(
    docs_root: Path, legs: Container[str] = STATS_LEGS
) -> dict[tuple[str, str, str], dict[str, tuple[float, float]]]:
    """``{(kind, system, dataset): {recording|metric: (errors, n)}}`` from the score files of ``legs``."""
    out: dict[tuple[str, str, str], dict[str, tuple[float, float]]] = defaultdict(dict)
    for path in sorted(docs_root.rglob('scores_*.json')):
        if _leg_of(path, docs_root) not in legs:
            continue
        system, _, dataset, kind = dataset_of(path)
        doc = json.loads(path.read_text(encoding='utf-8'))
        for rid, metrics in doc['recordings'].items():
            for name, cell in metrics.items():
                if cell.get('value') is not None and cell.get('n'):
                    out[(kind, system, dataset)][f'{rid}|{name}'] = (
                        cell['value'] * cell['n'],
                        float(cell['n']),
                    )
    return out


def _vectors(
    scores: Mapping[tuple[str, str, str], Mapping[str, tuple[float, float]]],
    kind: str,
    system: str,
    datasets: Iterable[str],
    metric: str,
) -> dict[str, tuple[float, float]]:
    found: dict[str, tuple[float, float]] = {}
    for dataset in datasets:
        for key, cell in scores.get((kind, system, dataset), {}).items():
            rid, _, name = key.partition('|')
            if name == metric:
                found[rid] = cell
    return found


def accuracy_rows(
    scores: Mapping[tuple[str, str, str], Mapping[str, tuple[float, float]]],
    *,
    n_resamples: int,
    seed: int,
) -> dict[str, Any]:
    """Pooled value and BCa 95 % CI per kind, pool, metric and system."""
    rows: dict[str, Any] = {}
    systems = sorted({k[1] for k in scores})
    for kind, metrics in METRICS.items():
        for pool, datasets in POOLS.items():
            for metric in metrics:
                for system in systems:
                    vec = _vectors(scores, kind, system, datasets, metric)
                    if not vec:
                        continue
                    num = [v[0] for v in vec.values()]
                    den = [v[1] for v in vec.values()]
                    ci = stats.ratio_ci(num, den, n_resamples=n_resamples, seed=seed)
                    rows.setdefault(kind, {}).setdefault(pool, {}).setdefault(metric, {})[
                        system
                    ] = {
                        'value': stats.pooled_ratio(num, den),
                        'n_recordings': len(vec),
                        'ci95': stats.interval_dict(ci),
                    }
    return rows


def _load_margin(
    thresholds: Mapping[str, Any], key: str | None, fallback: float
) -> tuple[str, float]:
    if key and key in thresholds.get('metrics', {}):
        return key, float(thresholds['metrics'][key]['max_delta_abs'])
    return 'plan section 1 (H2)', fallback


def comparison_rows(
    scores: Mapping[tuple[str, str, str], Mapping[str, tuple[float, float]]],
    thresholds: Mapping[str, Any],
    *,
    n_resamples: int,
    seed: int,
) -> dict[str, Any]:
    """Paired differences with TOST verdicts; Holm over the C-B claims of the family H2."""
    out: dict[str, Any] = {}
    family: dict[str, float] = {}
    for (kind, metric), (key, fallback) in MARGINS.items():
        lower_is_better = METRICS[kind][metric]
        threshold_key, margin = _load_margin(thresholds, key, fallback)
        for pool in ('meetings', 'ami', 'icsi'):
            for sys_a, sys_b in COMPARISONS:
                va = _vectors(scores, kind, sys_a, POOLS[pool], metric)
                vb = _vectors(scores, kind, sys_b, POOLS[pool], metric)
                ids = sorted(va.keys() & vb.keys())
                if not ids:
                    continue
                a = ([va[i][0] for i in ids], [va[i][1] for i in ids])
                b = ([vb[i][0] for i in ids], [vb[i][1] for i in ids])
                point, ci95 = stats.difference_ci(a, b, n_resamples=n_resamples, seed=seed)
                eq = stats.equivalence(
                    a,
                    b,
                    margin,
                    lower_is_better=lower_is_better,
                    n_resamples=n_resamples,
                    seed=seed,
                )
                p = None
                if len(ids) >= 3:
                    total = sum(a[1]) / 2 + sum(b[1]) / 2
                    p = stats.paired_permutation_p(
                        a[0], b[0], total, n_resamples=n_resamples, seed=seed
                    )
                name = f'{kind}.{metric}.{pool}.{sys_a}-{sys_b}'
                if p is not None and (sys_a, sys_b) == ('C', 'B') and pool == 'meetings':
                    family[name] = p
                out.setdefault(kind, {}).setdefault(pool, {}).setdefault(metric, {})[
                    f'{sys_a}-{sys_b}'
                ] = {
                    'estimate': point,
                    'n_recordings': len(ids),
                    'ci95': stats.interval_dict(ci95),
                    'ci90': stats.interval_dict(eq.ci90),
                    'margin': margin,
                    'margin_source': threshold_key,
                    'equivalent': eq.equivalent,
                    'better_ci95': eq.better_ci95,
                    'p_raw': p,
                    '_name': name,
                }
    holm = stats.holm_adjust(family)
    for kind_rows in out.values():
        for pool_rows in kind_rows.values():
            for metric_rows in pool_rows.values():
                for row in metric_rows.values():
                    row['p_holm'] = holm.get(row.pop('_name'))
                    row['verdict'] = _verdict(row)
    return out


def _verdict(row: Mapping[str, Any]) -> str:
    if row['equivalent'] is None:
        return 'no interval (too few recordings)'
    if row['better_ci95'] and row['p_holm'] is not None and row['p_holm'] < HOLM_ALPHA:
        return 'better'
    return 'equivalent' if row['equivalent'] else 'not shown'


def load_runs(docs_root: Path, legs: Container[str] = STATS_LEGS) -> list[RunDoc]:
    """Every ``run-*.json`` of ``legs`` under ``docs_root``, validated on read."""
    paths = sorted(p for p in docs_root.rglob('run-*.json') if _leg_of(p, docs_root) in legs)
    return [load_run(p) for p in paths]


def _flagged(run: RunDoc, load_limit: float = LOAD1_FLAG) -> bool:
    if run.preflight is not None and not run.preflight.ok:
        return True
    return any(f.throttle_flags or (f.load1_max or 0) > load_limit for f in run.files)


def _grid(
    runs: Sequence[RunDoc], system: str, recordings: Sequence[str], *, include_flagged: bool
) -> list[list[float]] | None:
    """``[recording][pass]`` wall seconds of the timed passes; rectangular or ``None``."""
    walls: dict[str, list[float]] = {r: [] for r in recordings}
    for run in runs:
        if run.system.id != system or run.pass_.kind != 'timed':
            continue
        if _flagged(run) and not include_flagged:
            continue
        for f in run.files:
            if f.recording_id in walls and f.status == 'completed' and f.wall_s is not None:
                walls[f.recording_id].append(f.wall_s)
    width = min((len(v) for v in walls.values()), default=0)
    return [v[:width] for v in walls.values()] if width else None


def speed_rows(runs: Sequence[RunDoc], *, n_resamples: int, seed: int) -> dict[str, Any]:
    """Pooled wall-time ratios per pair, with and without flagged passes, plus per-system RTF."""
    timed = [r for r in runs if r.pass_.kind == 'timed']
    recordings = sorted({f.recording_id for r in timed for f in r.files})
    out: dict[str, Any] = {'pairs': {}, 'per_system': {}}
    for sys_x, sys_y in SPEED_PAIRS:
        for flagged in (True, False):
            gx = _grid(timed, sys_x, recordings, include_flagged=flagged)
            gy = _grid(timed, sys_y, recordings, include_flagged=flagged)
            if not gx or not gy:
                continue
            ratio = stats.speed_ratio(gx, gy, n_resamples=n_resamples, seed=seed)
            out['pairs'].setdefault(f'{sys_x}/{sys_y}', {})[
                'with_flagged' if flagged else 'without_flagged'
            ] = {
                'ratio': ratio.ratio,
                'geometric_mean_ratio': ratio.geometric_mean_ratio,
                'ci95_two_sided': stats.interval_dict(ratio.ci95_two_sided),
                'lower_bound_one_sided_95': ratio.lower_bound_one_sided_95,
                'n_recordings': ratio.n_recordings,
                'n_passes': [ratio.n_passes_x, ratio.n_passes_y],
                'resamples': ratio.resamples,
                'seed': ratio.seed,
                'h1_supported': bool(
                    ratio.lower_bound_one_sided_95 is not None
                    and ratio.lower_bound_one_sided_95 > 1.0
                ),
            }
    for system in sorted({r.system.id for r in timed}):
        grid = _grid(timed, system, recordings, include_flagged=True)
        if not grid:
            continue
        durations = {f.recording_id: f.duration_s for r in timed for f in r.files}
        out['per_system'][system] = {
            'rtf_pooled': sum(sum(v) / len(v) for v in grid)
            / sum(durations[r] for r in recordings),
            'cv_wall_by_recording': {
                rec: stats.coefficient_of_variation(v)
                for rec, v in zip(recordings, grid, strict=True)
            },
        }
    return out


def identity_rows(runs: Sequence[RunDoc]) -> dict[str, Any]:
    """Share of equal result hashes between passes of the same recording, per system."""
    hashes: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for run in runs:
        for f in run.files:
            if f.result_sha256:
                hashes[run.system.id][f.recording_id].append(f.result_sha256)
    return {
        s: {'identity_rate': stats.identity_rate(h), 'n_recordings': len(h)}
        for s, h in sorted(hashes.items())
    }


def memory_rows(runs: Sequence[RunDoc]) -> dict[str, Any]:
    """Peak per-process VRAM per system and recording (max over passes), and H3's per-file check."""
    peaks: dict[str, dict[str, int]] = defaultdict(dict)
    for run in runs:
        for f in run.files:
            if f.peak_vram_process_mib is not None:
                cur = peaks[run.system.id].get(f.recording_id, 0)
                peaks[run.system.id][f.recording_id] = max(cur, f.peak_vram_process_mib)
    out: dict[str, Any] = {
        'peak_vram_process_mib': {s: dict(sorted(p.items())) for s, p in peaks.items()}
    }
    if 'C' in peaks and 'B' in peaks:
        shared = sorted(peaks['C'].keys() & peaks['B'].keys())
        out['h3_c_below_b_on_every_file'] = bool(shared) and all(
            peaks['C'][r] < peaks['B'][r] for r in shared
        )
    return out


def build_stats(
    docs_root: Path,
    thresholds_path: Path,
    *,
    n_resamples: int = stats.DEFAULT_RESAMPLES,
    seed: int = stats.DEFAULT_SEED,
) -> dict[str, Any]:
    """The whole ``ot-paper-stats/v1`` document for the results under ``docs_root``."""
    scores = load_scores(docs_root)
    thresholds = json.loads(thresholds_path.read_text(encoding='utf-8'))
    runs = load_runs(docs_root)
    return {
        'schema': stats.STATS_SCHEMA,
        'seed': seed,
        'resamples': n_resamples,
        'accuracy': accuracy_rows(scores, n_resamples=n_resamples, seed=seed),
        'comparisons': comparison_rows(scores, thresholds, n_resamples=n_resamples, seed=seed),
        'speed': speed_rows(runs, n_resamples=n_resamples, seed=seed),
        'identity': identity_rows(runs),
        'memory': memory_rows(runs),
        'n_run_files': len(runs),
    }
