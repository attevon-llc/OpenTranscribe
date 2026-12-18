"""The ladder report: rankings, the card-size view and the charts, as Markdown, HTML and JSON.

Sections and tables are built here and printed by the run report's own renderers
(``parity.run_render``), so the two reports share their look and their light and dark CSS. No metric
is computed in this file: it formats the rows of ``ladder_results`` and the choices of
``ladder_analysis``.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from parity.run_render import render_html as _render_html
from parity.run_render import render_markdown as _render_markdown
from parity.run_sections import LEGEND, NM, Figure, Section, Table, num, pct

from paper_bench import ladder_analysis as la
from paper_bench import ladder_figures

TITLE = 'Speech model ladder: accuracy, speed and GPU memory with diarization'
SCHEMA = 'ot-ladder-report/v1'
DATA_NOTE = (
    'Data: the AMI and ICSI meeting corpora only (licensed data that may be published). '
    'No other recording is in this report.'
)
CHARTS = (('speed_vs_wer', la.WER), ('speed_vs_der', la.DER))


@dataclass(slots=True)
class Report:
    """A built report: its sections, the JSON document and the charts to write beside it."""

    sections: list[Section]
    document: dict[str, Any]
    figures: list[Figure]


def _gib(mib: int | None) -> str:
    return NM if mib is None else f'{mib / 1024:.1f} GiB'


def _name(row: la.Row) -> str:
    return str(row.model)


def _fronts(rows: list[la.Row]) -> dict[str, set[str]]:
    return {m.key: {r.leg for r in la.pareto_front(rows, m)} for _, m in CHARTS}


def _ranking(rows: list[la.Row], fronts: dict[str, set[str]]) -> Table:
    headers = [
        '#',
        'Model',
        'Precision',
        'Diarization',
        'WER',
        'DER',
        'JER',
        'Speed (RTFx)',
        'Peak GPU memory',
        'Card class',
        'Pareto front',
    ]
    body = []
    for rank, r in enumerate(rows, 1):
        on = [m.upper() for m in ('wer', 'der') if r.leg in fronts[m]]
        label = la.vram_class(r.peak_vram_mib)
        body.append(
            [
                str(rank),
                _name(r),
                r.precision,
                r.diar_mode,
                pct(r.wer),
                pct(r.der),
                pct(r.jer),
                num(r.rtfx, 'x', 0),
                _gib(r.peak_vram_mib),
                NM if label is None else f'{label} GB',
                ', '.join(on) or '-',
            ]
        )
    return Table(headers, body)


def _pick(row: la.Row | None) -> str:
    if row is None:
        return str(NM)
    return (
        f'{row.model} {row.precision}: WER {pct(row.wer)}, {num(row.rtfx, "x", 0)}, '
        f'{_gib(row.peak_vram_mib)}'
    )


def _fits(best: list[la.ClassBest]) -> Table:
    headers = ['Card', 'Models that fit', 'Most accurate', 'Fastest within one WER point of it']
    return Table(
        headers,
        [
            [f'{b.card} GB', str(b.candidates), _pick(b.most_accurate), _pick(b.fastest_near_best)]
            for b in best
        ],
    )


def _classes(grouped: la.Grouped) -> Table:
    rows = [
        [f'{label} GB', ', '.join(f'{r.model} {r.precision}' for r in members) or '-']
        for label, members in grouped.classes.items()
    ]
    if grouped.unmeasured:
        rows.append([NM, ', '.join(f'{r.model} {r.precision}' for r in grouped.unmeasured)])
    return Table(['Smallest card that holds the measured peak', 'Models'], rows)


def _method(hardware: str) -> list[str]:
    return [
        DATA_NOTE,
        f'Card: {hardware}. Every leg ran on its own fresh stack with the engine as the only '
        'model runtime, one recording at a time, with speaker diarization on.',
        'WER is the pooled word error rate over every reference word (Whisper text normaliser). '
        'DER and JER are scored on the word turns with a 0.25 s collar. RTFx is audio seconds '
        'per wall second of the whole job (decoding, voice-activity detection, recognition and '
        'diarization). Peak GPU memory is the highest memory the engine process held during a '
        'recording, so it includes diarization and the CUDA context.',
        'A card of N GB is taken to hold any model whose measured peak is at most N GiB, so the '
        'answer for a bigger card may be a model of a smaller class. Nominal card sizes leave '
        'less than that for programs: leave headroom.',
    ]


def _figures(rows: list[la.Row]) -> list[Figure]:
    labels = {'wer': 'WER', 'der': 'DER'}
    figures = []
    for stem, metric in CHARTS:
        light = ladder_figures.scatter_svg(rows, metric, 'light')
        dark = ladder_figures.scatter_svg(rows, metric, 'dark')
        if light is None or dark is None:
            continue
        name = labels[metric.key]
        figures.append(
            Figure(
                f'Speed against {name}; the dashed line joins the models nothing beats on both.',
                f'Scatter of speed (RTFx) against {name} for every model, with the Pareto front',
                stem,
                light,
                dark,
            )
        )
    return figures


def build(rows: list[la.Row], hardware: str) -> Report:
    """The report of ``rows`` (one per finished leg)."""
    fronts = _fronts(rows)
    best = la.best_per_class(rows)
    grouped = la.group_by_class(rows)
    figures = _figures(rows)
    sections = [
        Section('What this measures', paragraphs=_method(hardware), bullets=[LEGEND]),
        Section(
            'Ranked by accuracy',
            tables=[('Lowest WER first', _ranking(la.rank_by_accuracy(rows), fronts))],
        ),
        Section(
            'Ranked by speed',
            tables=[('Highest RTFx first', _ranking(la.rank_by_speed(rows), fronts))],
        ),
        Section(
            'What fits on a card',
            tables=[
                ('The best model for each card size', _fits(best)),
                ('Models by the smallest card that holds them', _classes(grouped)),
            ],
        ),
        *(Section(f.caption.split(';')[0], figures=[f]) for f in figures),
    ]
    document = {
        'schema': SCHEMA,
        'data': 'AMI and ICSI only',
        'hardware': hardware,
        'wer_tolerance': la.WER_TOLERANCE,
        'rows': [asdict(r) for r in rows],
        'pareto': {m.key: [r.leg for r in la.pareto_front(rows, m)] for _, m in CHARTS},
        'classes': {k: [r.leg for r in v] for k, v in grouped.classes.items()},
        'unmeasured': [r.leg for r in grouped.unmeasured],
        'fits_on_a_card': [
            {
                'card_gb': b.card,
                'candidates': b.candidates,
                'most_accurate': None if b.most_accurate is None else asdict(b.most_accurate),
                'fastest_within_one_wer_point': None
                if b.fastest_near_best is None
                else asdict(b.fastest_near_best),
            }
            for b in best
        ],
    }
    return Report(sections, document, figures)


def render_markdown(report: Report) -> str:
    """The report as Markdown (charts are linked by file name)."""
    return str(_render_markdown(TITLE, report.sections))


def render_html(report: Report) -> str:
    """The report as one self-contained HTML file, charts inline, light and dark."""
    return str(_render_html(TITLE, report.sections))


def write(report: Report, out: Path) -> list[Path]:
    """Write ``ladder.md``, ``ladder.html``, ``ladder.json`` and each chart's two SVGs into ``out``."""
    out.mkdir(parents=True, exist_ok=True)
    files = {
        'ladder.md': render_markdown(report),
        'ladder.html': render_html(report),
        'ladder.json': json.dumps(report.document, indent=2, sort_keys=True) + '\n',
    }
    for fig in report.figures:
        files[f'{fig.stem}.light.svg'] = fig.light
        files[f'{fig.stem}.dark.svg'] = fig.dark
    for name, text in files.items():
        (out / name).write_text(text, encoding='utf-8')
    return [out / name for name in files]
