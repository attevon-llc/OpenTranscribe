#!/usr/bin/env python3
"""Score speaker detection and labelling against a stitched conversation's reference RTTM.

Run from the ``scripts`` directory::

    python -m speaker_stitch.score_speakers --ref conv.rttm --hyp transcript.json
    python -m speaker_stitch.score_speakers --ref conv.rttm --hyp live-events.jsonl --json out.json

``--hyp`` is an RTTM, an engine/app transcript JSON (segment level) or a live event log
(protocol v1 ``turn`` / ``speaker`` / ``speaker_relabel`` events, see ``hypothesis.py``);
``--format`` overrides the guess. Output (stdout summary, optional ``--json``,
schema ``ot-speaker-score/v1``):

* DER (NIST RT-09 definition, optimal mapping, overlap scored, optional ``--collar``) with
  missed / false alarm / confusion; see ``der.py`` for the references.
* speaker count: reference vs hypothesis, signed and absolute error, and the count of
  hypothesis speakers with at least ``--min-speaker-s`` of speech.
* merged hypothesis speakers (one label over several people) and split reference speakers
  (one person under several labels).
* label stability: per reference speaker, how often the dominant label changes between its
  turns over time (relabels); for live logs also the ``speaker_relabel`` event count.
* live logs only: time to first label per speaker, ``speaker`` event time minus the speaker's
  first reference onset (null when the speaker never got a label).
Exit status is 0; gating is left to the caller (compare the JSON to thresholds).
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any

from .clips import read_reference
from .der import DerResult, compute_der, count_relabels, label_stability, merged_and_split
from .hypothesis import LiveLog, load_hypothesis

SCHEMA = 'ot-speaker-score/v1'


def _first_label_times(
    ref: list[tuple[float, float, str]], res: DerResult, live: LiveLog
) -> dict[str, Any]:
    onset: dict[str, float] = {}
    for s, e, spk in ref:
        if e > s:
            onset[spk] = min(onset.get(spk, s), s)
    first_event: dict[str, float] = {}
    first_heard: dict[str, float] = {}
    for spk, t, fh in live.speaker_events:
        first_event[spk] = min(first_event.get(spk, t), t)
        if fh is not None:
            first_heard[spk] = min(first_heard.get(spk, fh), fh)
    per: dict[str, dict[str, float | str | None]] = {}
    for r in sorted(onset, key=onset.__getitem__):
        h = res.mapping.get(r)
        per[r] = {
            'hyp': h,
            'onset_s': onset[r],
            'label_latency_s': None if h not in first_event else first_event[h] - onset[r],
            'first_heard_lag_s': None if h not in first_heard else first_heard[h] - onset[r],
        }
    lat = [v['label_latency_s'] for v in per.values() if isinstance(v['label_latency_s'], float)]
    return {
        'per_speaker': per,
        'unlabelled': sum(1 for v in per.values() if v['label_latency_s'] is None),
        'median_s': statistics.median(lat) if lat else None,
        'max_s': max(lat) if lat else None,
        'relabel_events': len(live.relabels),
    }


def score(
    ref: list[tuple[float, float, str]],
    hyp: list[tuple[float, float, str]],
    live: LiveLog | None = None,
    collar: float = 0.0,
    min_speaker_s: float = 2.0,
) -> dict[str, Any]:
    """Compute every metric listed in the module header and return the report dict."""
    res = compute_der(ref, hyp, collar)
    merged, split = merged_and_split(res)
    seqs = label_stability(ref, hyp)
    relabels = {spk: count_relabels(seq) for spk, seq in seqs.items()}
    significant = sum(1 for t in res.scored_hyp_s if t >= min_speaker_s)
    report: dict[str, Any] = {
        'schema': SCHEMA,
        'collar_s': collar,
        'der': {
            'der': res.der,
            'ref_speech_s': res.ref_speech_s,
            'missed_s': res.missed_s,
            'false_alarm_s': res.false_alarm_s,
            'confusion_s': res.confusion_s,
            'mapping': res.mapping,
        },
        'speaker_count': {
            'ref': len(res.ref_labels),
            'hyp': len(res.hyp_labels),
            'hyp_significant': significant,
            'min_speaker_s': min_speaker_s,
            'error': len(res.hyp_labels) - len(res.ref_labels),
            'abs_error': abs(len(res.hyp_labels) - len(res.ref_labels)),
        },
        'merged_hyp_speakers': merged,
        'split_ref_speakers': split,
        'label_stability': {
            'relabels_total': sum(relabels.values()),
            'speakers_with_relabels': sorted(s for s, n in relabels.items() if n),
            'per_speaker': relabels,
        },
    }
    if live is not None:
        report['time_to_first_label'] = _first_label_times(ref, res, live)
    return report


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument('--ref', type=Path, required=True, help='reference RTTM of the stitched file')
    ap.add_argument('--hyp', type=Path, required=True)
    ap.add_argument('--format', choices=('auto', 'rttm', 'transcript', 'live'), default='auto')
    ap.add_argument('--collar', type=float, default=0.0, help='no-score zone around ref turns')
    ap.add_argument('--min-speaker-s', type=float, default=2.0)
    ap.add_argument('--json', type=Path, help='also write the full report here')
    args = ap.parse_args(argv)
    hyp, live = load_hypothesis(args.hyp, args.format)
    report = score(read_reference(args.ref), hyp, live, args.collar, args.min_speaker_s)
    if args.json:
        args.json.write_text(json.dumps(report, indent=1, sort_keys=True) + '\n')
    d, c = report['der'], report['speaker_count']
    print(
        f'DER {d["der"]:.4f} (miss {d["missed_s"]:.1f}s fa {d["false_alarm_s"]:.1f}s '
        f'conf {d["confusion_s"]:.1f}s of {d["ref_speech_s"]:.1f}s)\n'
        f'speakers ref {c["ref"]} hyp {c["hyp"]} (>= {c["min_speaker_s"]:.0f}s: '
        f'{c["hyp_significant"]}) error {c["error"]:+d}\n'
        f'merged {len(report["merged_hyp_speakers"])} split {len(report["split_ref_speakers"])} '
        f'relabels {report["label_stability"]["relabels_total"]}'
    )
    if 'time_to_first_label' in report:
        t = report['time_to_first_label']
        print(f'first label: median {t["median_s"]} max {t["max_s"]} unlabelled {t["unlabelled"]}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
