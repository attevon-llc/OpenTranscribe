"""The ladder's speed-against-error charts, one SVG per colour theme.

Built on the paper's figure setup (``figures._pyplot``: matplotlib, Agg backend). The report shows
the light and the dark picture through ``prefers-color-scheme``, so each chart is drawn twice with
its own colours. Colour is the model family (Okabe-Ito hues, kept distinct under colour-vision
deficiency); the marker is the precision; the Pareto front is joined by a line and labelled in the
legend, so the chart reads without colour as well.
"""

from __future__ import annotations

import io
from collections.abc import Sequence
from typing import Any

from paper_bench.figures import _pyplot
from paper_bench.ladder_analysis import Metric, Row, pareto_front

THEMES: dict[str, dict[str, Any]] = {
    'light': {
        'figure.facecolor': '#ffffff',
        'axes.facecolor': '#ffffff',
        'text.color': '#1b1f24',
        'axes.labelcolor': '#1b1f24',
        'axes.edgecolor': '#6b7480',
        'xtick.color': '#1b1f24',
        'ytick.color': '#1b1f24',
        'grid.color': '#d8dee4',
    },
    'dark': {
        'figure.facecolor': '#0f1318',
        'axes.facecolor': '#0f1318',
        'text.color': '#e6e9ed',
        'axes.labelcolor': '#e6e9ed',
        'axes.edgecolor': '#8b95a1',
        'xtick.color': '#e6e9ed',
        'ytick.color': '#e6e9ed',
        'grid.color': '#38414b',
    },
}
FAMILY_COLOURS = {
    'light': {'whisper': '#0072B2', 'parakeet': '#D55E00'},
    'dark': {'whisper': '#56B4E9', 'parakeet': '#E69F00'},
}
MARKERS = {'fp16': 'o', 'int8': 's'}
FRONT_COLOUR = {'light': '#1b1f24', 'dark': '#e6e9ed'}


def _label(row: Row) -> str:
    return row.model if row.precision == 'fp16' else f'{row.model} {row.precision}'


def _key(points: Sequence[Row], palette: dict[str, str], theme: str) -> list[Any]:
    """Legend entries for the families and precisions that appear (colour and marker)."""
    from matplotlib.lines import Line2D

    grey = FRONT_COLOUR[theme]
    families = sorted({r.family for r in points})
    precisions = sorted({r.precision for r in points})
    return [
        *(
            Line2D(
                [], [], marker='o', linestyle='', color=palette.get(f, palette['whisper']), label=f
            )
            for f in families
        ),
        *(
            Line2D([], [], marker=MARKERS.get(p, 'o'), linestyle='', color=grey, label=p)
            for p in precisions
        ),
    ]


def scatter_svg(rows: Sequence[Row], metric: Metric, theme: str) -> str | None:
    """SVG of speed (RTFx, log scale) against ``metric`` in percent; ``None`` with nothing to draw."""
    points = [r for r in rows if r.rtfx is not None and metric.get(r) is not None]
    if not points:
        return None
    plt = _pyplot()
    front = pareto_front(points, metric)
    palette = FAMILY_COLOURS[theme]
    with plt.rc_context({**THEMES[theme], 'svg.fonttype': 'none', 'font.size': 8}):
        fig, ax = plt.subplots(figsize=(7.2, 4.4))
        for row in points:
            err = (metric.get(row) or 0.0) * 100
            ax.scatter(
                row.rtfx,
                err,
                marker=MARKERS.get(row.precision, 'o'),
                color=palette.get(row.family, palette['whisper']),
                s=28,
                zorder=3,
            )
            ax.annotate(
                _label(row), (row.rtfx, err), textcoords='offset points', xytext=(4, 4), fontsize=6
            )
        ax.plot(
            [r.rtfx for r in front],
            [(metric.get(r) or 0.0) * 100 for r in front],
            color=FRONT_COLOUR[theme],
            linewidth=1.0,
            linestyle='--',
            drawstyle='steps-post',
            zorder=2,
            label='Pareto front',
        )
        ax.set_xscale('log')
        ax.set_xlabel('speed, RTFx (audio seconds per second, whole job; higher is faster)')
        ax.set_ylabel(f'{metric.label} (%, lower is better)')
        ax.grid(True, which='both', linewidth=0.4)
        ax.legend(
            handles=[*_key(points, palette, theme), *ax.get_legend_handles_labels()[0]],
            loc='upper right',
            fontsize=7,
            frameon=False,
        )
        fig.tight_layout()
        buffer = io.StringIO()
        fig.savefig(buffer, format='svg', metadata={'Date': None})
        plt.close(fig)
    return buffer.getvalue()
