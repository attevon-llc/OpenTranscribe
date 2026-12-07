#!/usr/bin/env python3
r"""Figures comparing a real meeting excerpt with stitched files (waveform, spectrogram, turn stats).

Run from the ``scripts`` directory::

    python -m speaker_stitch.compare --real-wav /mnt/nas/datasets/speech/ami/audio/EN2002a.Mix-Headset.wav \
        --real-start 600 --stitched before=old.wav:old.rttm --stitched after=new.wav:new.rttm \
        --out .claude/tmp/speaker-stitch/compare

Writes ``waveform_spectrogram.png`` (real excerpt then each stitched file, same 60 s length)
and ``histograms.png`` (floor-transfer offsets and run lengths, real pooled quantiles versus
each stitched RTTM). Statistics come from ``measure.py`` so real and stitched use one definition.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np

from .audio import SAMPLE_RATE, read_samples
from .clips import read_reference
from .measure import STATS_PATH, load_stats, runs_by_speaker, turn_taking

EXCERPT_S = 60.0


def _load(path: Path, start_s: float) -> np.ndarray:
    return read_samples(path, int(start_s * SAMPLE_RATE), int(EXCERPT_S * SAMPLE_RATE))


def _panel(axes: tuple[plt.Axes, plt.Axes], x: np.ndarray, title: str) -> None:
    t = np.arange(len(x)) / SAMPLE_RATE
    axes[0].plot(t, x, linewidth=0.3, color='tab:blue')
    axes[0].set_ylim(-1, 1)
    axes[0].set_title(title, loc='left', fontsize=9)
    axes[0].set_ylabel('amplitude')
    axes[1].specgram(x, NFFT=512, Fs=SAMPLE_RATE, noverlap=256, cmap='magma', vmin=-120, vmax=-30)
    axes[1].set_ylabel('Hz')
    axes[1].set_xlabel('seconds')


def waveform_figure(real: np.ndarray, stitched: dict[str, np.ndarray], out: Path) -> None:
    """One waveform + spectrogram pair per signal, stacked."""
    panels = {'real AMI excerpt': real, **stitched}
    fig, axs = plt.subplots(2 * len(panels), 1, figsize=(14, 3.2 * len(panels)))
    for i, (name, x) in enumerate(panels.items()):
        _panel((axs[2 * i], axs[2 * i + 1]), x, name)
    fig.tight_layout()
    fig.savefig(out, dpi=110)
    plt.close(fig)


def histogram_figure(real_stats: dict[str, Any], stitched_rttm: dict[str, Path], out: Path) -> None:
    """Histograms of floor-transfer offsets and run lengths, real versus stitched."""
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(14, 4.5))
    series: dict[str, tuple[list[float], list[float]]] = {
        'real meetings': (
            list(real_stats['fto_s']['quantiles']),
            list(real_stats['run_s']['quantiles']),
        )
    }
    for name, path in stitched_rttm.items():
        tt = turn_taking(runs_by_speaker(read_reference(path)))
        series[name] = (tt['fto'], tt['run_s'])
    fto_bins = np.linspace(-3, 3, 49)
    run_bins = np.linspace(0, 20, 41)
    for name, (fto, runs) in series.items():
        a1.hist(
            fto,
            bins=fto_bins,
            density=True,
            histtype='step',
            linewidth=1.6,
            label=f'{name} (n={len(fto)})',
        )
        a2.hist(
            np.clip(runs, 0, 20),
            bins=run_bins,
            density=True,
            histtype='step',
            linewidth=1.6,
            label=name,
        )
    a1.set_title('floor-transfer offset (negative = overlap)')
    a1.set_xlabel('seconds')
    a2.set_title('speech run length (capped at 20 s)')
    a2.set_xlabel('seconds')
    a1.legend()
    fig.tight_layout()
    fig.savefig(out, dpi=110)
    plt.close(fig)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument('--real-wav', type=Path, required=True)
    ap.add_argument('--real-start', type=float, default=600.0)
    ap.add_argument('--stitched', action='append', required=True, metavar='NAME=WAV:RTTM')
    ap.add_argument(
        '--stitched-start', type=float, default=20.0, help='excerpt start in stitched files'
    )
    ap.add_argument('--stats', type=Path, default=STATS_PATH)
    ap.add_argument('--out', type=Path, required=True)
    args = ap.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    wavs: dict[str, np.ndarray] = {}
    rttms: dict[str, Path] = {}
    for spec in args.stitched:
        name, _, rest = spec.partition('=')
        wav, _, rttm = rest.partition(':')
        wavs[f'stitched: {name}'] = _load(Path(wav), args.stitched_start)
        rttms[f'stitched: {name}'] = Path(rttm)
    waveform_figure(
        _load(args.real_wav, args.real_start), wavs, args.out / 'waveform_spectrogram.png'
    )
    histogram_figure(load_stats(args.stats), rttms, args.out / 'histograms.png')
    print(args.out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
