"""The words of a run report: every number formatted once, as tables and notes.

``run_render.py`` turns these sections into Markdown and HTML without touching a number, so the two
files cannot disagree. A value that was not measured prints as ``n/m`` (never blank, never 0) and
every table is followed by that legend.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from parity.make_corpora import CITATION, LICENCE
from parity.run_report_doc import COMPARED, FLAG_MIN_POINTS, FLAG_RATIO

NM = 'n/m'
MINUS = '\u2212'
LEGEND = f'{NM} = not measured.'


@dataclass(slots=True)
class Table:
    """One table: column headers and rows of already formatted strings."""

    headers: list[str]
    rows: list[list[str]]


@dataclass(slots=True)
class Figure:
    """A chart in both colour themes: SVG text of each, and the file stem they are written under."""

    caption: str
    alt: str
    stem: str
    light: str
    dark: str


@dataclass(slots=True)
class Section:
    """One titled part of the report: tables with captions, paragraphs and bullet notes."""

    title: str
    paragraphs: list[str] = field(default_factory=list)
    tables: list[tuple[str, Table]] = field(default_factory=list)  # (caption, table)
    bullets: list[str] = field(default_factory=list)
    figures: list[Figure] = field(default_factory=list)


def pct(v: float | None) -> str:
    """A fraction as a percentage with its unit, or ``n/m``."""
    return NM if v is None else f'{v * 100:.2f} %'


def num(v: float | None, unit: str, digits: int = 1) -> str:
    """A number with its unit, or ``n/m``."""
    return NM if v is None else f'{v:,.{digits}f}{unit}'


def minutes(seconds: float | None) -> str:
    """Seconds as minutes with the unit, or ``n/m``."""
    return NM if seconds is None else f'{seconds / 60:.1f} min'


def signed_points(points: float) -> str:
    """A change in percentage points with an explicit sign (a true minus sign for a drop)."""
    text = f'{abs(points):.1f}'
    if float(text) == 0.0:
        return '0.0 pp'
    return f'{"+" if points > 0 else MINUS}{text} pp'


def speed_words(ratio: float) -> str:
    """A speed ratio in words: "2.4 times faster", "1.3 times slower" or "same speed"."""
    text = f'{ratio:.1f}'
    if float(text) == 1.0:
        return 'same speed'
    return f'{text}\u00d7 faster' if ratio > 1 else f'{1 / ratio:.1f}\u00d7 slower'


def delta_text(delta: dict[str, Any] | None) -> str:
    """The printed form of one comparison delta, or ``n/m``."""
    if delta is None:
        return NM
    if delta['kind'] == 'points':
        return signed_points(delta['points'])
    return speed_words(delta['speed_ratio'])


# (summary key, label, formatter)
ROWS: list[tuple[str, str, Any]] = [
    ('recordings', 'Recordings in the run', lambda v: str(v)),
    ('labelled', 'Recordings with a reference', lambda v: str(v)),
    ('scored', 'Recordings scored', lambda v: str(v)),
    ('audio_hours_scored', 'Audio scored', lambda v: num(v, ' h', 2)),
    ('wer_mean', 'WER, mean of recordings', pct),
    ('wer_pooled', 'WER, pooled over all reference words (repo normaliser)', pct),
    ('wer_whisper', 'WER, Whisper normaliser (for published comparisons)', pct),
    ('cpwer_pooled', 'cpWER, pooled', pct),
    ('der_025', 'DER, collar 0.25 s, word-derived reference turns', pct),
    ('der_0', 'DER, no collar, word-derived reference turns', pct),
    ('jer', 'JER, word-derived reference turns', pct),
    ('der_025_seg', 'DER, collar 0.25 s, segment RTTM (descriptive)', pct),
    ('der_0_seg', 'DER, no collar, segment RTTM (descriptive)', pct),
    ('rtfx_median', 'RTFx, median (audio seconds per wall second)', lambda v: num(v, '\u00d7')),
    ('rtfx_p95', 'RTFx, 95th percentile', lambda v: num(v, '\u00d7')),
    ('upload_to_done_median_s', 'Upload to done, median', lambda v: num(v, ' s')),
    ('peak_vram_mib', 'Peak VRAM (card)', lambda v: NM if v is None else f'{v:,} MiB'),
]


def _failures(summary: dict[str, Any]) -> str:
    failed = summary['failures']
    if failed is None:
        return NM
    if not failed:
        return 'none'
    return f'{len(failed)}: ' + ', '.join(f'{f["id"]} ({f["status"]})' for f in failed)


def summary_section(runs: list[dict[str, Any]], comparison: list[dict[str, Any]]) -> Section:
    """Section 1: one column per run, then the change of every later run against the first."""
    sec = Section('1. Summary')
    labels = [r['label'] for r in runs]
    rows = [['Paper eligibility', *(r['eligibility'] for r in runs)]]
    for key, name, fmt in ROWS:
        rows.append(
            [name, *(fmt(r['summary'][key]) if r['summary'][key] is not None else NM for r in runs)]
        )
    rows.insert(len(rows) - 4, ['Failures', *(_failures(r['summary']) for r in runs)])
    sec.tables.append(('Per run', Table(['Metric', *labels], rows)))
    if comparison:
        base = runs[0]['label']
        by_metric: dict[str, dict[str, str]] = {}
        for row in comparison:
            by_metric.setdefault(row['metric'], {})[row['other']] = delta_text(row['delta'])
        names = {key: name for key, name, _f in ROWS}
        crows = [
            [names[m], *(by_metric[m][r['label']] for r in runs[1:])]
            for m in COMPARED
            if m in by_metric
        ]
        sec.tables.append(
            (
                f'Change against {base} (accuracy in percentage points, speed as a ratio)',
                Table(['Metric', *(f'{r["label"]} vs {base}' for r in runs[1:])], crows),
            )
        )
        sets = {tuple(sorted(r['datasets'])) for r in runs}
        if len(sets) > 1 or len({r['summary']['scored'] for r in runs}) > 1:
            sec.paragraphs.append(
                'Warning: the runs did not score the same recordings; the changes mix a '
                'difference in the engine with a difference in the material.'
            )
    sec.paragraphs.append(LEGEND)
    for run in runs:
        sec.bullets.extend(f'{run["label"]}: {line}' for line in run['not_measured'])
    return sec


def _flag(rec: dict[str, Any]) -> str:
    return {
        'high': f'WER far above the run median ({FLAG_RATIO:g}x and {FLAG_MIN_POINTS * 100:g} pp)',
        'ok': 'ok',
    }.get(rec['flag'] or '', NM)


def per_recording_section(runs: list[dict[str, Any]]) -> Section:
    """Section 2: one table per run, one row per recording."""
    sec = Section('2. Per recording')
    headers = [
        'Recording',
        'Dataset',
        'Duration',
        'Model',
        'WER',
        'cpWER',
        'DER (0.25 s)',
        'JER',
        'RTFx',
        'Upload to done',
        'Status',
        'WER check',
    ]
    for run in runs:
        rows = []
        for r in run['recordings']:
            s = r['scores']
            rows.append(
                [
                    r['id'],
                    r['dataset'] or 'no reference',
                    minutes(r['duration_s']),
                    r['model'] or NM,
                    pct(s.get('wer')),
                    pct(s.get('cpwer')),
                    pct(s.get('der_025')),
                    pct(s.get('jer')),
                    num(r['rtfx'], '\u00d7'),
                    num(r['upload_to_done_s'], ' s'),
                    r['status'],
                    _flag(r),
                ]
            )
        sec.tables.append((f'Run {run["label"]}', Table(headers, rows)))
    sec.paragraphs.append(LEGEND)
    return sec


def speed_section(runs: list[dict[str, Any]]) -> Section:
    """Section 3: time per stage, seconds per stage and recording, and peak VRAM."""
    sec = Section('3. Speed detail')
    for run in runs:
        stages = run['stages']
        if stages:
            rows = [
                [
                    st['stage'],
                    str(st['recordings']),
                    num(st['total_s'], ' s'),
                    num(st['median_s'], ' s'),
                    num(st['median_rtf'], ' s per audio s', 4),
                    pct(st['share']),
                ]
                for st in stages
            ]
            sec.tables.append(
                (
                    f'Run {run["label"]}: time per stage',
                    Table(
                        [
                            'Stage',
                            'Recordings',
                            'Total',
                            'Median',
                            'Median RTF',
                            'Share of stage time',
                        ],
                        rows,
                    ),
                )
            )
            names = [st['stage'] for st in stages]
            per = [
                [r['id'], *(num(r['stages_s'].get(n), ' s') for n in names)]
                for r in run['recordings']
                if r['stages_s']
            ]
            sec.tables.append(
                (
                    f'Run {run["label"]}: seconds per stage and recording',
                    Table(['Recording', *names], per),
                )
            )
        else:
            sec.bullets.append(f'{run["label"]}: stage times not measured (no stages in run.json).')
        vram = run['vram']
        if vram is None:
            sec.bullets.append(f'{run["label"]}: peak VRAM not measured (no usable vram.tsv).')
        else:
            sec.bullets.append(
                f'{run["label"]}: card memory peaked at {vram["peak_mib"]:,} MiB '
                f'(first sample {vram["first_mib"]:,} MiB, {vram["samples"]} samples).'
            )
    sec.paragraphs.append(LEGEND)
    return sec


def method_section(runs: list[dict[str, Any]], method: dict[str, Any]) -> Section:
    """Section 4: what was scored with, under which licence, and how to read the numbers."""
    sec = Section('4. Method notes')
    opts = {r['label']: r['scorer_options'] for r in runs}
    sha = next(
        (
            o['asr'].get('whisper_spelling_sha256')
            for o in opts.values()
            if o.get('asr', {}).get('whisper_spelling_sha256')
        ),
        None,
    )
    v = method['versions']
    sec.bullets += [
        'Scores are the scorer files of the paper pipeline (ot-parity-score/v1, written by '
        'score_asr_parity.py and score_diar_parity.py); this report reads them and computes no metric.',
        'WER and cpWER: the repo normaliser (lowercase, diacritics and punctuation stripped, apostrophes '
        'kept) on both sides; the registered WER is the repo-normaliser one. The Whisper English '
        'normaliser row is for comparison with published numbers only'
        + (f' (spelling map sha256 {sha}).' if sha else '.'),
        'DER: pyannote collar 0.25 (0.125 s each side of a reference boundary) and collar 0; overlap is '
        'scored. The registered reference turns are built from the reference word times; the segment '
        'RTTM rows are descriptive. JER has no collar.',
        'Pooled rates are ratios of sums over all words or seconds, never means of per-recording rates.',
        'Scored region: the reference scored region clipped to the hypothesis audio duration, both sides cropped.',
        f'WER check: flagged when a recording WER is over {FLAG_RATIO:g} times the run median and at least '
        f'{FLAG_MIN_POINTS * 100:g} pp above it; needs 3 or more scored recordings.',
        'RTFx = audio seconds per wall second from upload to completion on a local, shared stack; it is not '
        "timing-grade. The paper's timing numbers come from its timed legs (ot-paper-run/v1).",
        f'Scorer versions: meeteval {v["meeteval"]}, pyannote.metrics {v["pyannote.metrics"]}, '
        f'transformers {v["transformers"]}. Code commit: {method["git_commit"] or NM}.',
    ]
    datasets = sorted({d for r in runs for d in r['datasets']})
    if datasets:
        sec.bullets.append(f'Reference corpora scored: {", ".join(datasets)}.')
    if any(d in ('ami', 'icsi') for d in datasets):
        sec.bullets.append(
            f'AMI and ICSI licence: {LICENCE}. {CITATION.split("; full references")[0]}.'
        )
    for run in runs:
        if not run['eligibility'].startswith('paper-eligible'):
            sec.bullets.append(
                f'{run["label"]}: local only \u2014 not paper-eligible. Only AMI and ICSI numbers may be '
                'published; any other recording is a development check.'
            )
    return sec


def build_sections(report: dict[str, Any]) -> list[Section]:
    """The four report sections, in order, from the ``report.json`` document."""
    runs = report['runs']
    return [
        summary_section(runs, report['comparison']),
        per_recording_section(runs),
        speed_section(runs),
        method_section(runs, report['method']),
    ]
