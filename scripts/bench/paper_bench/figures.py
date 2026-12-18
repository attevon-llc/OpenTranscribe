"""Figures of the paper from the stats document: vector PDFs, one palette for the four systems.

matplotlib (3.11, in the repo venv; docs: https://matplotlib.org/stable/users/explain/figure/
index.html), Agg backend, PDF output with embedded fonts. Colours are the Okabe-Ito set, chosen to
stay distinct under colour-vision deficiency; every interval is drawn as an interval, never a bar of
means alone (plan section 9.1).
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

PALETTE = {'A': '#0072B2', 'B': '#E69F00', 'B-fp16': '#CC79A7', 'C': '#009E73', 'C-pk': '#56B4E9'}
ORDER = ('A', 'B', 'B-fp16', 'C', 'C-pk')


def _pyplot() -> Any:
    import matplotlib

    matplotlib.use('Agg')
    matplotlib.rcParams['pdf.fonttype'] = 42
    import matplotlib.pyplot as plt

    return plt


def accuracy_figure(doc: Mapping[str, Any], out: Path, pool: str = 'meetings') -> Path | None:
    """Point and 95 % CI of WER and of word-reference DER per system; ``None`` if no data."""
    plt = _pyplot()
    panels = [
        ('asr', 'wer', 'WER'),
        ('diar_words', 'der_collar_0.25', 'DER (0.25 collar, word turns)'),
    ]
    fig, axes = plt.subplots(1, len(panels), figsize=(7, 2.6))
    drawn = False
    for ax, (kind, metric, title) in zip(axes, panels, strict=True):
        rows = doc.get('accuracy', {}).get(kind, {}).get(pool, {}).get(metric, {})
        for x, system in enumerate(s for s in ORDER if s in rows):
            row = rows[system]
            ci = row['ci95']
            lo = row['value'] if ci['low'] is None else ci['low']
            hi = row['value'] if ci['high'] is None else ci['high']
            ax.errorbar(
                x,
                row['value'],
                yerr=[[row['value'] - lo], [hi - row['value']]],
                fmt='o',
                color=PALETTE[system],
                capsize=3,
            )
            ax.annotate(
                system, (x, row['value']), textcoords='offset points', xytext=(6, 4), fontsize=7
            )
            drawn = True
        ax.set_title(title, fontsize=8)
        ax.set_xticks([])
        ax.set_xlim(-0.5, len(ORDER) - 0.5)
    if not drawn:
        plt.close(fig)
        return None
    fig.tight_layout()
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out)
    plt.close(fig)
    return out


def speed_figure(doc: Mapping[str, Any], out: Path) -> Path | None:
    """Pooled wall-time ratio per system pair with its two-sided 95 % CI; ``None`` if no data."""
    plt = _pyplot()
    pairs = doc.get('speed', {}).get('pairs', {})
    rows = [(name, v['with_flagged']) for name, v in pairs.items() if 'with_flagged' in v]
    if not rows:
        return None
    fig, ax = plt.subplots(figsize=(3.8, 0.6 + 0.5 * len(rows)))
    for y, (name, row) in enumerate(rows):
        ci = row['ci95_two_sided']
        lo = row['ratio'] if ci['low'] is None else ci['low']
        hi = row['ratio'] if ci['high'] is None else ci['high']
        ax.errorbar(
            row['ratio'],
            y,
            xerr=[[row['ratio'] - lo], [hi - row['ratio']]],
            fmt='o',
            color=PALETTE[name.split('/')[1]],
            capsize=3,
        )
    ax.axvline(1.0, color='0.5', linewidth=0.8)
    ax.set_yticks(range(len(rows)), [r[0] for r in rows])
    ax.set_xlabel('wall-time ratio (first / second)')
    fig.tight_layout()
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out)
    plt.close(fig)
    return out
