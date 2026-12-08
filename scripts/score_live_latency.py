#!/usr/bin/env python3
r"""Score a live run: latency, label stability and committed-word stability.

CPU only, no model, no network. Reads the ``ot-live-run/v1`` log that ``ot-live-sim`` wrote
(``engine/crates/ot-engine-bench/src/report.rs`` documents the lines) and writes one
``ot-live-latency/v1`` file whose ``aggregate`` has the shape ``scripts/parity_gate.py`` reads
(``{name: {"value": x}}``), so ``parity_gate.py --live-report`` gates it against the ``live.*``
rules of ``docs/benchmark-corpus/parity_thresholds.json``.

    python3 scripts/score_live_latency.py --run run.jsonl --out live-latency.json \\
        [--hyp-dir DIR] [--truth truth.json]

What is measured, and from what:

* **From the event log** (the end-to-end view, network included): the first-word latency of every
  word (first event holding it, minus the send time of the frame that held the end of the word),
  finalisation per word and per utterance, speaker-label latency (the ``speaker`` event, minus the
  send time of its ``first_heard`` sample), identity latency, relabels, erasure latency against
  ``mark`` lines, and whether a committed word ever changed.
* **From the engine's own histograms** (``metrics`` lines, the end scrape minus the start scrape):
  the server-side rows of plan section 3.8, as p50 and p95 by linear interpolation inside the
  bucket (the usual ``histogram_quantile`` estimate; precision is the bucket width).

Percentiles of the event log use the nearest-rank definition: the value at rank ``ceil(q * n)``.
``--hyp-dir`` also writes one ``ot-parity-hyp/v1`` file per session (final words and the last
``turn`` of each start), shifted into recording time by the plan's ``audio_offset_s``, for
``score_asr_parity.py`` and ``score_diar_parity.py``. Exit 0 on success, 2 on bad input.
"""

from __future__ import annotations

import argparse
import bisect
import json
import math
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

RUN_SCHEMA = 'ot-live-run/v1'
OUT_SCHEMA = 'ot-live-latency/v1'
HYP_SCHEMA = 'ot-parity-hyp/v1'
SAMPLE_RATE = 16_000
REDECODE_ENGINES = ('parakeet', 'whisper')
REDECODE_BUCKETS = (1, 4, 8)

# Engine histogram -> gate key. The unit of every one is seconds; the gate keys are milliseconds.
ENGINE_HISTOGRAMS = {
    'ot_engine_live_ingress_seconds': 'live.transport.ingress_ms',
    'ot_engine_live_chunk_latency_seconds': 'live.streaming.chunk_ms',
    'ot_engine_live_speaker_label_seconds': 'live.diar.label_ms',
    'ot_engine_live_voiceprint_lookup_seconds': 'live.vp.lookup_ms@100k',
    'ot_engine_live_identity_seconds': 'live.vp.identity_ms',
    'ot_engine_live_voiceprint_sync_seconds': 'live.vp.sync_ms',
}


class InputError(Exception):
    """Bad input: exit code 2."""


@dataclass
class Run:
    """A parsed run log."""

    plan: dict[str, Any]
    frames: dict[int, tuple[list[int], list[int]]] = field(default_factory=dict)
    events: dict[int, list[tuple[int, dict[str, Any]]]] = field(default_factory=dict)
    marks: list[dict[str, Any]] = field(default_factory=list)
    metrics: dict[str, str] = field(default_factory=dict)


def load_run(path: Path) -> Run:
    """Parse ``path``; a missing header, an unknown schema or a malformed line is an error."""
    frames: dict[int, list[tuple[int, int]]] = defaultdict(list)
    run = Run(plan={})
    seen_header = False
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except OSError as exc:
        raise InputError(f'cannot read {path}: {exc}') from exc
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            kind = row['k']
            if kind == 'run':
                if row.get('schema') != RUN_SCHEMA:
                    raise InputError(
                        f'{path}: schema {row.get("schema")!r}, expected {RUN_SCHEMA!r}'
                    )
                run.plan, seen_header = row.get('plan') or {}, True
            elif kind == 'f':
                frames[int(row['s'])].append((int(row['fs']), int(row['us'])))
            elif kind == 'e':
                run.events.setdefault(int(row['s']), []).append((int(row['us']), row['ev']))
            elif kind == 'mark':
                run.marks.append(row)
            elif kind == 'metrics':
                run.metrics[str(row['phase'])] = str(row['text'])
        except (KeyError, ValueError, TypeError) as exc:
            raise InputError(f'{path}:{number}: malformed line ({exc})') from exc
    if not seen_header:
        raise InputError(f'{path}: no `run` header line')
    for session, items in frames.items():
        items.sort()
        run.frames[session] = ([fs for fs, _ in items], [us for _, us in items])
    return run


def send_us(run: Run, session: int, sample: int) -> int | None:
    """Send time of the frame that holds ``sample`` (the last frame starting at or before it)."""
    frames = run.frames.get(session)
    if not frames or not frames[0]:
        return None
    index = bisect.bisect_right(frames[0], max(sample, 0)) - 1
    return frames[1][max(index, 0)]


def nearest_rank(values: list[float], q: float) -> float:
    """The value at rank ``ceil(q * n)`` of the sorted values (``q`` in (0, 1])."""
    ordered = sorted(values)
    return ordered[max(math.ceil(q * len(ordered)) - 1, 0)]


def _sample(seconds: float) -> int:
    return round(seconds * SAMPLE_RATE) - 1


def _engine_of(events: list[tuple[int, dict[str, Any]]]) -> str:
    for _, ev in events:
        if ev.get('type') == 'ready':
            return str(ev.get('engine') or 'auto')
    return 'auto'


def _word_latencies(run: Run, session: int, ev_types: tuple[str, ...]) -> list[float]:
    """Milliseconds from the send of each word's last sample to the first event holding it."""
    seen: set[tuple[int, float]] = set()
    out: list[float] = []
    for us, ev in run.events.get(session, []):
        if ev.get('type') not in ev_types:
            continue
        utt = int(ev.get('utt', 0))
        for word in ev.get('words', []):
            key = (utt, round(float(word['end']), 3))
            if key in seen:
                continue
            seen.add(key)
            sent = send_us(run, session, _sample(float(word['end'])))
            if sent is not None:
                out.append((us - sent) / 1000)
    return out


def _eou_latencies(run: Run, session: int) -> list[float]:
    """Milliseconds from the endpoint's send to the utterance's last ``final``."""
    last: dict[int, tuple[int, float]] = {}
    for us, ev in run.events.get(session, []):
        if ev.get('type') == 'final' and ev.get('eou') and ev.get('words'):
            last[int(ev.get('utt', 0))] = (us, float(ev['words'][-1]['end']))
    out = []
    for us, end in last.values():
        sent = send_us(run, session, _sample(end))
        if sent is not None:
            out.append((us - sent) / 1000)
    return out


def committed_word_violations(run: Run) -> tuple[int, int]:
    """``(changed or misplaced committed words, non-increasing seq)``: both must be 0.

    A ``final`` carries ``idx``, the word index it appends at; so the words of an utterance are an
    append-only list. A ``final`` that lands anywhere but at the end, or re-sends a word with other
    text, has changed a committed word. The engine numbers a session's frames from 0 (its
    ``ready`` is seq 0), so the first seq of a session is compared with nothing.
    """
    changed = seq_bad = 0
    for session, events in run.events.items():
        committed: dict[int, list[str]] = defaultdict(list)
        last_seq = -1
        for _, ev in events:
            if 'seq' in ev:
                seq_bad += int(int(ev['seq']) <= last_seq)
                last_seq = int(ev['seq'])
            if ev.get('type') != 'final':
                continue
            words = committed[int(ev.get('utt', 0))]
            at, texts = int(ev.get('idx', len(words))), [str(w['w']) for w in ev.get('words', [])]
            if at < len(words):
                changed += int(words[at : at + len(texts)] != texts or at + len(texts) > len(words))
            elif at > len(words):
                changed += 1
            if at + len(texts) > len(words):
                words.extend(texts[len(words) - at :])
        del session
    return changed, seq_bad


def _speaker_latencies(run: Run, session: int) -> list[float]:
    out = []
    for us, ev in run.events.get(session, []):
        if ev.get('type') == 'speaker':
            sent = send_us(run, session, _sample(float(ev.get('first_heard', 0))))
            if sent is not None:
                out.append((us - sent) / 1000)
    return out


def _identity(run: Run, session: int, truth: dict[str, str]) -> tuple[list[float], int, int]:
    """Identity latency per speaker, and ``(HIGH matches, HIGH matches that were right)``."""
    heard: dict[int, float] = {}
    first: dict[int, int] = {}
    high = right = 0
    for us, ev in run.events.get(session, []):
        kind, speaker = ev.get('type'), ev.get('speaker')
        if kind == 'speaker':
            heard[int(speaker)] = float(ev.get('first_heard', 0))
        elif kind in ('speaker_identity', 'speaker_suggestion') and speaker is not None:
            first.setdefault(int(speaker), us)
            if kind == 'speaker_identity' or ev.get('band') == 'high':
                high += 1
                right += int(truth.get(str(speaker)) == ev.get('profile_uuid'))
    out = []
    for speaker, us in first.items():
        sent = send_us(run, session, _sample(heard.get(speaker, 0)))
        if sent is not None:
            out.append((us - sent) / 1000)
    return out, high, right


def _erasure_ms(run: Run) -> list[float]:
    """For each ``delete`` mark: the last event naming that profile after it, in milliseconds."""
    out = []
    for mark in run.marks:
        if mark.get('name') != 'delete':
            continue
        last = 0
        for events in run.events.values():
            for us, ev in events:
                named = ev.get('profile_uuid') == mark.get('profile')
                if (
                    named
                    and us >= mark['us']
                    and ev.get('type') in ('speaker_identity', 'speaker_suggestion')
                ):
                    last = max(last, us - mark['us'])
        out.append(last / 1000)
    return out


def _relabels_per_speaker_10min(run: Run) -> float:
    """Worst session: relabels after the first 60 s, per speaker, per 10 minutes."""
    worst = 0.0
    for events in run.events.values():
        speakers = {ev.get('speaker') for _, ev in events if ev.get('type') == 'speaker'}
        late = sum(
            1
            for _, ev in events
            if ev.get('type') == 'speaker_relabel' and float(ev.get('t', 0)) > 60
        )
        duration = max((float(ev.get('t', 0)) for _, ev in events), default=0.0)
        if speakers and duration > 0:
            worst = max(worst, late / len(speakers) / (duration / 600))
    return worst


def _parse_histograms(text: str) -> dict[str, list[tuple[float, float]]]:
    """``name -> [(le, cumulative count)]`` summed over every label set but ``le``."""
    buckets: dict[str, dict[float, float]] = defaultdict(lambda: defaultdict(float))
    pattern = re.compile(r'^(\w+)_bucket\{([^}]*)\}\s+([0-9.eE+-]+)$')
    for line in text.splitlines():
        match = pattern.match(line.strip())
        if not match:
            continue
        name, labels, value = match.groups()
        le = re.search(r'le="([^"]+)"', labels)
        if le:
            bound = math.inf if le.group(1) == '+Inf' else float(le.group(1))
            buckets[name][bound] += float(value)
    return {name: sorted(b.items()) for name, b in buckets.items()}


def histogram_quantile(q: float, buckets: list[tuple[float, float]]) -> float | None:
    """Prometheus ``histogram_quantile``: linear interpolation inside the bucket the rank is in."""
    if not buckets or buckets[-1][1] <= 0:
        return None
    rank = q * buckets[-1][1]
    previous_bound, previous_count = 0.0, 0.0
    for bound, count in buckets:
        if count >= rank:
            if math.isinf(bound):
                return previous_bound
            width = count - previous_count
            return (
                bound
                if width == 0
                else previous_bound + (bound - previous_bound) * (rank - previous_count) / width
            )
        previous_bound, previous_count = bound, count
    return None


def engine_rows(run: Run) -> dict[str, tuple[float, float, int]]:
    """``gate key -> (p50 ms, p95 ms, observations)`` from the end scrape minus the start scrape."""
    end = _parse_histograms(run.metrics.get('end', ''))
    start = _parse_histograms(run.metrics.get('start', ''))
    out = {}
    for name, key in ENGINE_HISTOGRAMS.items():
        after = dict(end.get(name, []))
        before = dict(start.get(name, []))
        delta = sorted((le, count - before.get(le, 0.0)) for le, count in after.items())
        p50, p95 = histogram_quantile(0.5, delta), histogram_quantile(0.95, delta)
        if p50 is not None and p95 is not None:
            out[key] = (p50 * 1000, p95 * 1000, int(delta[-1][1]))
    return out


def _add_percentiles(agg: dict[str, dict[str, float]], key: str, values: list[float]) -> None:
    if values:
        agg[f'{key}.p50'] = {'value': nearest_rank(values, 0.5), 'n': len(values)}
        agg[f'{key}.p95'] = {'value': nearest_rank(values, 0.95), 'n': len(values)}


def score(run: Run, truth: dict[str, dict[str, str]] | None = None) -> dict[str, Any]:
    """The ``ot-live-latency/v1`` document for ``run``."""
    truth = truth or {}
    agg: dict[str, dict[str, float]] = {}
    first_word: dict[str, list[float]] = defaultdict(list)
    final_word: list[float] = []
    eou: list[float] = []
    label: list[float] = []
    identity: list[float] = []
    high = right = 0
    sessions_per_engine: dict[str, int] = defaultdict(int)
    for session, events in run.events.items():
        engine = _engine_of(events)
        sessions_per_engine[engine] += 1
        first_word[engine] += _word_latencies(run, session, ('partial', 'final'))
        final_word += _word_latencies(run, session, ('final',))
        eou += _eou_latencies(run, session)
        label += _speaker_latencies(run, session)
        latency, h, r = _identity(run, session, truth.get(str(session), {}))
        identity, high, right = identity + latency, high + h, right + r
    streaming: list[float] = []
    for engine, values in first_word.items():
        if engine in REDECODE_ENGINES:
            bucket = max(
                (b for b in REDECODE_BUCKETS if b <= sessions_per_engine[engine]), default=1
            )
            _add_percentiles(agg, f'live.redecode.{engine}.s{bucket}.first_word_ms', values)
        else:
            streaming += values
    _add_percentiles(agg, 'live.streaming.first_word_ms', streaming)
    _add_percentiles(agg, 'live.streaming.eou_final_ms', eou)
    _add_percentiles(agg, 'live.final.word_ms', final_word)
    _add_percentiles(agg, 'live.diar.label_ms', label)
    _add_percentiles(agg, 'live.vp.identity_ms', identity)
    for key, (p50, p95, n) in engine_rows(run).items():
        agg[f'{key}.p50'] = {'value': p50, 'n': n}
        agg[f'{key}.p95'] = {'value': p95, 'n': n}
    changed, seq_bad = committed_word_violations(run)
    agg['live.committed_word_changes'] = {'value': changed + seq_bad}
    agg['live.diar.relabels_per_speaker_10min'] = {'value': _relabels_per_speaker_10min(run)}
    if high:
        agg['live.vp.high_precision'] = {'value': right / high, 'n': high}
    erasure = _erasure_ms(run)
    if erasure:
        agg['live.vp.erasure_ms'] = {'value': max(erasure), 'n': len(erasure)}
    return {
        'schema': OUT_SCHEMA,
        'sessions': len(run.events),
        'aggregate': dict(sorted(agg.items())),
    }


def hypotheses(run: Run, system: str = 'live') -> dict[str, dict[str, Any]]:
    """One ``ot-parity-hyp/v1`` document per session, in recording time."""
    planned = {int(s['index']): s for s in run.plan.get('sessions', [])}
    docs = {}
    for session, events in run.events.items():
        info = planned.get(session, {})
        shift = float(info.get('audio_offset_s', 0.0))
        words, turns = [], {}
        for _, ev in events:
            if ev.get('type') == 'final':
                speaker = ev.get('speaker')
                words += [
                    {
                        'w': w['w'],
                        'start': w['start'] + shift,
                        'end': w['end'] + shift,
                        'speaker': None if speaker is None else f'S{speaker}',
                        'p': w.get('conf'),
                    }
                    for w in ev.get('words', [])
                ]
            elif ev.get('type') == 'turn':
                turns[float(ev['start'])] = {
                    'start': float(ev['start']) + shift,
                    'end': float(ev['end']) + shift,
                    'speaker': f'S{ev["speaker"]}',
                }
        duration = max((float(ev.get('t', 0)) for _, ev in events), default=0.0) + shift
        docs[f'{info.get("recording_id", "session")}.s{session}'] = {
            'schema': HYP_SCHEMA,
            'recording_id': info.get('recording_id', f'session-{session}'),
            'system': system,
            'words': words,
            'turns': [turns[k] for k in sorted(turns)],
            'duration_s': duration,
        }
    return docs


def main(argv: list[str] | None = None) -> int:
    """Score ``--run`` into ``--out`` (and ``--hyp-dir``); 0 done, 2 bad input."""
    parser = argparse.ArgumentParser(description=(__doc__ or '').split('\n\n')[0])
    parser.add_argument('--run', type=Path, required=True, help='the ot-live-run/v1 log')
    parser.add_argument('--out', type=Path, required=True, help='the ot-live-latency/v1 file')
    parser.add_argument(
        '--hyp-dir', type=Path, help='write one ot-parity-hyp/v1 file per session here'
    )
    parser.add_argument(
        '--truth', type=Path, help='{"<session>": {"<speaker number>": "<profile uuid>"}}'
    )
    args = parser.parse_args(argv)
    try:
        run = load_run(args.run)
        truth = json.loads(args.truth.read_text()) if args.truth else None
    except (InputError, OSError, json.JSONDecodeError) as exc:
        print(f'score_live_latency: {exc}', file=sys.stderr)
        return 2
    args.out.write_text(json.dumps(score(run, truth), indent=2, sort_keys=True) + '\n')
    if args.hyp_dir:
        args.hyp_dir.mkdir(parents=True, exist_ok=True)
        for name, doc in hypotheses(run).items():
            (args.hyp_dir / f'{name}.json').write_text(json.dumps(doc, indent=2) + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
