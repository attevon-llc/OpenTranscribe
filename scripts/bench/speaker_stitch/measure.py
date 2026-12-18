#!/usr/bin/env python3
r"""Measure turn-taking and levels of real meetings so stitched conversations can match them.

Run from the ``scripts`` directory::

    python -m speaker_stitch.measure --out speaker_stitch/measured/conversation_stats.json

Meetings: the AMI ``test`` split plus every ``--icsi-every``-th ICSI meeting (reference RTTMs
and, for levels, the audio; nothing is written under the corpus root). Per meeting and pooled:

* floor-transfer offset (FTO): start of a new speaker's run minus the end of the previous
  floor holder's run; negative means overlap. Same definition family as Heldner & Edlund
  (2010), "Pauses, gaps and overlaps in conversations", J. Phonetics 38(4):555-568, who report
  most transfers within about +-200 ms with frequent small overlaps; Stivers et al.
  (2009), PNAS 106(26):10587, report a modal transition near 200 ms across ten languages.
* run durations, and pauses of the same speaker between two runs (runs are RTTM segments of
  one speaker bridged across pauses up to 0.25 s).
* backchannel rate: runs of at most 1 s that start while another speaker holds the floor and
  end before that speaker's run does (counted per minute of meeting, not part of the FTO).
* speech level (mean-square dBFS of frames inside single-speaker regions) and room-tone level
  (median frame level of frames at least 0.5 s from any annotated speech), 25 ms frames.
The output JSON also stores empirical quantile tables that ``compose.py`` samples from.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import wave
from pathlib import Path
from typing import Any

import numpy as np

from .audio import SAMPLE_RATE
from .clips import DEFAULT_ROOT, merge_intervals, read_reference, single_speaker_intervals

BRIDGE_S = 0.25
BACKCHANNEL_MAX_S = 1.0
FTO_RANGE_S = (-3.0, 3.0)
PAUSE_MAX_S = 3.0
N_QUANTILES = 201
FRAME_S = 0.025
STATS_PATH = Path(__file__).parent / 'measured' / 'conversation_stats.json'


def runs_by_speaker(turns: list[tuple[float, float, str]]) -> list[tuple[float, float, str]]:
    """Per-speaker bridged runs, sorted by start."""
    by: dict[str, list[tuple[float, float]]] = {}
    for s, e, spk in turns:
        by.setdefault(spk, []).append((s, e))
    runs = [(s, e, spk) for spk, iv in by.items() for s, e in merge_intervals(iv, BRIDGE_S)]
    return sorted(runs)


def turn_taking(runs: list[tuple[float, float, str]]) -> dict[str, list[float]]:
    """Floor-transfer offsets, same-speaker pauses, run lengths and backchannel durations."""
    fto: list[float] = []
    pauses: list[float] = []
    backchannels: list[float] = []
    holder: tuple[float, float, str] | None = None
    for s, e, spk in runs:
        if holder is None:
            holder = (s, e, spk)
            continue
        hs, he, hspk = holder
        if spk != hspk and s < he and e - s <= BACKCHANNEL_MAX_S and e <= he + 0.3:
            backchannels.append(e - s)
            continue
        if spk != hspk:
            fto.append(s - he)
        elif s - he <= PAUSE_MAX_S:
            pauses.append(s - he)
        holder = (s, e, spk) if spk != hspk else (hs, max(e, he), spk)
    return {
        'fto': [x for x in fto if FTO_RANGE_S[0] <= x <= FTO_RANGE_S[1]],
        'pauses': pauses,
        'run_s': [e - s for s, e, _ in runs],
        'backchannel_s': backchannels,
    }


def _frame_db(path: Path) -> np.ndarray:
    with wave.open(str(path), 'rb') as w:
        raw = w.readframes(w.getnframes())
    x = np.frombuffer(raw, dtype='<i2').astype(np.float64) / 32768.0
    n = int(FRAME_S * SAMPLE_RATE)
    x = x[: len(x) // n * n].reshape(-1, n)
    return np.asarray(10.0 * np.log10(np.mean(x * x, axis=1) + 1e-12))


def levels(path: Path, turns: list[tuple[float, float, str]]) -> dict[str, float]:
    """Speech and room-tone level of a meeting (dBFS, mean-square) and their difference."""
    db = _frame_db(path)
    centre = (np.arange(len(db)) + 0.5) * FRAME_S
    single = [iv for ivs in single_speaker_intervals(turns, 0.5, 1.0, 1e9).values() for iv in ivs]
    speech = np.zeros(len(db), dtype=bool)
    for s, e in single:
        speech |= (centre >= s) & (centre <= e)
    near = np.zeros(len(db), dtype=bool)
    for s, e in merge_intervals([(s - 0.5, e + 0.5) for s, e, _ in turns]):
        near |= (centre >= s) & (centre <= e)
    sp = float(10 * np.log10(np.mean(10 ** (db[speech] / 10)))) if speech.any() else float('nan')
    quiet = db[~near]
    noise = float(np.median(quiet)) if quiet.size else float('nan')
    return {'speech_dbfs': sp, 'room_tone_dbfs': noise, 'snr_db': sp - noise}


def quantiles(values: list[float]) -> list[float]:
    """``N_QUANTILES`` evenly spaced empirical quantiles (min .. max)."""
    return [float(v) for v in np.quantile(values, np.linspace(0.0, 1.0, N_QUANTILES))]


def _summary(values: list[float]) -> dict[str, float]:
    a = np.asarray(values)
    return {
        'n': int(a.size),
        'mean': float(a.mean()),
        'median': float(np.median(a)),
        'p05': float(np.quantile(a, 0.05)),
        'p95': float(np.quantile(a, 0.95)),
    }


def select_meetings(root: Path, icsi_every: int) -> list[dict[str, str]]:
    """AMI test meetings plus every ``icsi_every``-th ICSI meeting from the corpus manifest."""
    with (root / 'MANIFEST.tsv').open(newline='') as f:
        rows = sorted(
            csv.DictReader(f, delimiter='\t'), key=lambda r: (r['dataset'], r['meeting_id'])
        )
    ami = [r for r in rows if r['dataset'] == 'ami' and r['split'] == 'test']
    icsi = [r for r in rows if r['dataset'] == 'icsi'][::icsi_every]
    return ami + icsi


def measure(root: Path, icsi_every: int = 9) -> dict[str, Any]:
    """Measure the selected meetings and return the stats document."""
    pooled: dict[str, list[float]] = {'fto': [], 'pauses': [], 'run_s': [], 'backchannel_s': []}
    meetings: dict[str, Any] = {}
    minutes = 0.0
    for row in select_meetings(root, icsi_every):
        turns = read_reference(root / row['reference_rttm'])
        tt = turn_taking(runs_by_speaker(turns))
        for k, v in tt.items():
            pooled[k].extend(v)
        dur_min = float(row['duration_s']) / 60.0
        minutes += dur_min
        lv = levels(root / row['audio_path'], turns)
        meetings[row['meeting_id']] = {
            'dataset': row['dataset'],
            'minutes': dur_min,
            'fto_median_s': float(np.median(tt['fto'])) if tt['fto'] else None,
            'backchannels_per_min': len(tt['backchannel_s']) / dur_min,
            **lv,
        }
    snr = [m['snr_db'] for m in meetings.values() if np.isfinite(m['snr_db'])]
    return {
        'schema': 'ot-conversation-stats/v1',
        'method': 'see speaker_stitch/measure.py header',
        'meetings': meetings,
        'minutes': minutes,
        'fto_s': {
            **_summary(pooled['fto']),
            'quantiles': quantiles(pooled['fto']),
            'share_overlap': float(np.mean(np.asarray(pooled['fto']) < 0)),
        },
        'pause_s': {**_summary(pooled['pauses']), 'quantiles': quantiles(pooled['pauses'])},
        'run_s': {**_summary(pooled['run_s']), 'quantiles': quantiles(pooled['run_s'])},
        'backchannel': {
            **_summary(pooled['backchannel_s']),
            'per_min': len(pooled['backchannel_s']) / minutes,
        },
        'snr_db': {
            'median': float(np.median(snr)),
            'p05': float(np.quantile(snr, 0.05)),
            'p95': float(np.quantile(snr, 0.95)),
        },
    }


def load_stats(path: Path = STATS_PATH) -> dict[str, Any]:
    """Read the committed stats document."""
    data: dict[str, Any] = json.loads(path.read_text())
    return data


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument('--root', type=Path, default=DEFAULT_ROOT)
    ap.add_argument('--icsi-every', type=int, default=9)
    ap.add_argument('--out', type=Path, default=STATS_PATH)
    args = ap.parse_args(argv)
    stats = measure(args.root, args.icsi_every)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(stats, indent=1, sort_keys=True) + '\n')
    f = stats['fto_s']
    print(
        f'{len(stats["meetings"])} meetings, {stats["minutes"]:.0f} min; FTO n={f["n"]} '
        f'median {f["median"]:.3f}s overlap share {f["share_overlap"]:.2f}; '
        f'backchannels {stats["backchannel"]["per_min"]:.2f}/min; '
        f'SNR median {stats["snr_db"]["median"]:.1f} dB'
    )
    return 0


if __name__ == '__main__':
    sys.exit(main())
