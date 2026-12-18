#!/usr/bin/env python3
r"""Score a live run: latency, label stability and committed-word stability.

CPU only, no model, no network. Reads the ``ot-live-run/v1`` log that ``ot-live-sim`` wrote
(``engine/crates/ot-engine-bench/src/report.rs`` documents the lines) and writes one
``ot-live-latency/v1`` file whose ``aggregate`` has the shape ``scripts/bench/parity_gate.py`` reads
(``{name: {"value": x}}``), so ``parity_gate.py --live-report`` gates it against the ``live.*``
rules of ``docs/results/benchmark-corpus/parity_thresholds.json``.

    python3 scripts/bench/score_live_latency.py --run run.jsonl --out live-latency.json \\
        [--hyp-dir DIR] [--truth truth.json] [--ref DIR]

What is measured, and from what:

* **From the event log** (the end-to-end view, network included), per word: first display (the
  first event showing any text at the word's position), first correct display (the first event
  from which the word's final text is shown and never changes), and the final; each minus the
  send time of the frame that held the end of the word. A word is identified by its position,
  ``(utt, index)``: a ``final``'s words sit at its ``idx``, a ``partial``'s words start at the
  count of words already final in that utterance (a partial holds the whole uncommitted tail, so
  a shorter partial withdraws the words it no longer shows). Keying by position, not by end time,
  counts a word once when the engine re-times it ("Hello" 11.87 s became "Hello," 12.67 s). The
  word end is the one the event reported; with ``--ref`` it is also the matched reference word's
  end (``*_ref_ms`` rows and ``ref_match_rate``). Also: the unstable partial word ratio (UPWR,
  Shangguan et al. 2020, arXiv 2006.01416: shown words that later changed or disappeared, over
  final words), end of utterance to its last ``final``, speaker-label latency (the ``speaker``
  event, minus the send time of its ``first_heard`` sample), identity latency, relabels, erasure
  latency against ``mark`` lines, and whether a committed word ever changed.
* **From the engine's own histograms** (``metrics`` lines, the end scrape minus the start scrape):
  the server-side rows of plan section 3.8, as p50 and p95 by linear interpolation inside the
  bucket (the usual ``histogram_quantile`` estimate; precision is the bucket width).

Percentiles of the event log use the nearest-rank definition: the value at rank ``ceil(q * n)``;
p50, p95 and p99 are written with ``n``.
``--hyp-dir`` also writes one ``ot-parity-hyp/v1`` file per session (final words and the last
``turn`` of each start), shifted into recording time by the plan's ``audio_offset_s``, for
``score_asr_parity.py`` and ``score_diar_parity.py``. Exit 0 on success, 2 on bad input.
"""

from __future__ import annotations

import argparse
import bisect
import difflib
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
                # `due` (when the frame's audio was complete) over `us` (when it left): a late
                # send would otherwise hide its lateness from every latency (coordinated omission).
                frames[int(row['s'])].append((int(row['fs']), int(row.get('due', row['us']))))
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
    """Due time (send time in an older log) of the frame that holds ``sample``."""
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


def _lookahead_of(events: list[tuple[int, dict[str, Any]]]) -> int | None:
    """A streaming session's lookahead from its ``ready`` tick: a chunk is ``1 + L`` 80 ms frames."""
    for _, ev in events:
        if ev.get('type') == 'ready' and ev.get('tick_ms'):
            return max(round(float(ev['tick_ms']) / 80) - 1, 0)
    return None


def _engine_of(events: list[tuple[int, dict[str, Any]]]) -> str:
    for _, ev in events:
        if ev.get('type') == 'ready':
            return str(ev.get('engine') or 'auto')
    return 'auto'


@dataclass
class Word:
    """Everything shown at one word position: ``(us, text or None when withdrawn, end s)``."""

    shown: list[tuple[int, str | None, float]] = field(default_factory=list)
    final: tuple[int, str, float] | None = None

    def show(self, us: int, text: str | None, end: float) -> None:
        """Record what the position holds from ``us`` on."""
        self.shown.append((us, text, end))

    def first_display(self) -> tuple[int, float] | None:
        """``(us, end)`` of the first event that showed any text here."""
        return next(((us, end) for us, text, end in self.shown if text is not None), None)

    def first_correct(self) -> tuple[int, float] | None:
        """``(us, end)`` from which the final text is shown and never changes."""
        if self.final is None:
            return None
        since = None
        for us, text, end in self.shown:
            if text != self.final[1]:
                since = None
            elif since is None:
                since = (us, end)
        return since

    def changes(self) -> int:
        """Times a shown text was replaced or withdrawn (a never-final word disappeared too)."""
        texts = [text for _, text, _ in self.shown]
        n = sum(1 for a, b in zip(texts, texts[1:], strict=False) if a is not None and b != a)
        return n + int(self.final is None and bool(texts) and texts[-1] is not None)


def word_positions(run: Run, session: int) -> dict[tuple[int, int], Word]:
    """Every word position of ``session``, keyed ``(utt, index)``, in event order."""
    words: dict[tuple[int, int], Word] = {}
    committed: dict[int, int] = defaultdict(int)
    shown_to: dict[int, int] = defaultdict(int)
    for us, ev in run.events.get(session, []):
        kind = ev.get('type')
        if kind not in ('partial', 'final'):
            continue
        utt = int(ev.get('utt', 0))
        items = ev.get('words', [])
        base = int(ev.get('idx', committed[utt])) if kind == 'final' else committed[utt]
        for i, item in enumerate(items):
            word = words.setdefault((utt, base + i), Word())
            word.show(us, str(item['w']), float(item['end']))
            if kind == 'final' and word.final is None:
                word.final = (us, str(item['w']), float(item['end']))
        if kind == 'final':
            committed[utt] = max(committed[utt], base + len(items))
        else:
            for index in range(base + len(items), shown_to[utt]):
                seen = words.get((utt, index))
                if seen and seen.final is None and seen.shown and seen.shown[-1][1] is not None:
                    seen.show(us, None, seen.shown[-1][2])
            shown_to[utt] = base + len(items)
    return dict(sorted(words.items()))


def _normal(text: str) -> str:
    return re.sub(r"[^\w']", '', text.lower())


def reference_ends(
    run: Run, session: int, words: dict[tuple[int, int], Word], ref_dir: Path
) -> tuple[dict[tuple[int, int], float], int]:
    """Reference word ends in session time for the final words matched to a reference word.

    The session's final words are aligned to the reference words inside the session's span with
    ``difflib.SequenceMatcher`` over normalised text. Returns ``(ends, final words)``.
    """
    finals = [(key, word.final) for key, word in words.items() if word.final is not None]
    info: dict[str, Any] = next(
        (s for s in run.plan.get('sessions', []) if int(s.get('index', -1)) == session), {}
    )
    path = ref_dir / f'{info.get("recording_id", "")}.json'
    if not finals or not path.is_file():
        return {}, len(finals)
    offset = float(info.get('audio_offset_s', 0.0))
    samples = run.frames.get(session, ([0], []))[0]
    span = (samples[-1] if samples else 0) / SAMPLE_RATE + 1.0
    try:
        ref_words = json.loads(path.read_text(encoding='utf-8'))['words']
    except (OSError, ValueError, KeyError) as exc:
        raise InputError(f'{path}: unreadable reference ({exc})') from exc
    ref = sorted(
        (float(w['start']), float(w['end']) - offset, _normal(str(w['w'])))
        for w in ref_words
        if offset <= float(w['start']) <= offset + span
    )
    hyp = [_normal(final[1]) for _, final in finals]
    matcher = difflib.SequenceMatcher(None, hyp, [w[2] for w in ref], autojunk=False)
    ends = {}
    for block in matcher.get_matching_blocks():
        for k in range(block.size):
            ends[finals[block.a + k][0]] = ref[block.b + k][1]
    return ends, len(finals)


def _latency(run: Run, session: int, us: int, end: float) -> float | None:
    sent = send_us(run, session, _sample(end))
    return None if sent is None else (us - sent) / 1000


@dataclass
class WordRows:
    """Per-word latencies of one engine prefix, in milliseconds."""

    rows: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    changes: int = 0
    finals: int = 0
    matched: int = 0

    def add(self, name: str, value: float | None) -> None:
        """Keep ``value`` under ``name`` when the frame lookup found one."""
        if value is not None:
            self.rows[name].append(value)


def collect_words(
    run: Run, session: int, out: WordRows, ref_dir: Path | None
) -> dict[tuple[int, int], float]:
    """Add ``session``'s word rows to ``out``; return its reference word ends."""
    words = word_positions(run, session)
    ends, _ = reference_ends(run, session, words, ref_dir) if ref_dir else ({}, 0)
    for key, word in words.items():
        out.changes += word.changes()
        stages = {'first_word': word.first_display(), 'first_correct': word.first_correct()}
        stages['final_word'] = (word.final[0], word.final[2]) if word.final else None
        for name, stage in stages.items():
            if stage is None:
                continue
            out.add(f'{name}_ms', _latency(run, session, stage[0], stage[1]))
            if key in ends:
                out.add(f'{name}_ref_ms', _latency(run, session, stage[0], ends[key]))
        out.finals += int(word.final is not None)
    out.matched += len(ends)
    return ends


def _eou_latencies(
    run: Run, session: int, ref_ends: dict[tuple[int, int], float]
) -> tuple[list[float], list[float]]:
    """Milliseconds from the end of speech to the utterance's last ``final``.

    The first list takes the end of speech from the engine's last word, the second from the
    latest matched reference word of the utterance (empty without ``--ref``).
    """
    last: dict[int, tuple[int, float]] = {}
    for us, ev in run.events.get(session, []):
        if ev.get('type') == 'final' and ev.get('eou') and ev.get('words'):
            last[int(ev.get('utt', 0))] = (us, float(ev['words'][-1]['end']))
    hyp, ref = [], []
    for utt, (us, end) in last.items():
        value = _latency(run, session, us, end)
        if value is not None:
            hyp.append(value)
        speech_end = max((e for (u, _), e in ref_ends.items() if u == utt), default=None)
        value = None if speech_end is None else _latency(run, session, us, speech_end)
        if value is not None:
            ref.append(value)
    return hyp, ref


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
        if kind == 'speaker' and speaker is not None:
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
        for name, q in (('p50', 0.5), ('p95', 0.95), ('p99', 0.99)):
            agg[f'{key}.{name}'] = {'value': nearest_rank(values, q), 'n': len(values)}


def _prefix(engine: str, sessions: int) -> str:
    """Gate-key prefix: one per re-decode engine and session bucket, one for streaming."""
    if engine not in REDECODE_ENGINES:
        return 'live.streaming'
    bucket = max((b for b in REDECODE_BUCKETS if b <= sessions), default=1)
    return f'live.redecode.{engine}.s{bucket}'


def _add_lookahead_rows(
    agg: dict[str, dict[str, float]], run: Run, engines: dict[int, str]
) -> None:
    """Copy the ``live.streaming.*`` rows to ``live.la<L>.streaming.*`` at one lookahead.

    Done when every streaming session ran at one lookahead ``L`` other than 1: the plain rows'
    bounds are lookahead-1 figures, and ``parity_gate.py --key-prefix live.la<L>.streaming.``
    gates the run by its own.
    """
    lookaheads = {
        _lookahead_of(run.events[s])
        for s, engine in engines.items()
        if engine not in REDECODE_ENGINES
    }
    if len(lookaheads) != 1 or None in lookaheads or 1 in lookaheads:
        return
    lookahead = lookaheads.pop()
    for key, row in list(agg.items()):
        if key.startswith('live.streaming.'):
            agg[key.replace('live.streaming.', f'live.la{lookahead}.streaming.', 1)] = dict(row)


def score(
    run: Run, truth: dict[str, dict[str, str]] | None = None, ref_dir: Path | None = None
) -> dict[str, Any]:
    """The ``ot-live-latency/v1`` document for ``run`` (``ref_dir``: reference anchoring)."""
    truth = truth or {}
    agg: dict[str, dict[str, float]] = {}
    eou: list[float] = []
    eou_ref: list[float] = []
    label: list[float] = []
    identity: list[float] = []
    high = right = 0
    engines = {session: _engine_of(events) for session, events in run.events.items()}
    counts: dict[str, int] = defaultdict(int)
    for engine in engines.values():
        counts[engine] += 1
    per_prefix: dict[str, WordRows] = defaultdict(WordRows)
    for session, engine in engines.items():
        ref_ends = collect_words(run, session, per_prefix[_prefix(engine, counts[engine])], ref_dir)
        hyp, ref = _eou_latencies(run, session, ref_ends)
        eou, eou_ref = eou + hyp, eou_ref + ref
        label += _speaker_latencies(run, session)
        latency, h, r = _identity(run, session, truth.get(str(session), {}))
        identity, high, right = identity + latency, high + h, right + r
    for prefix, rows in per_prefix.items():
        for name, values in rows.rows.items():
            _add_percentiles(agg, f'{prefix}.{name}', values)
        if rows.finals:
            agg[f'{prefix}.upwr'] = {'value': rows.changes / rows.finals, 'n': rows.finals}
            if ref_dir:
                agg[f'{prefix}.ref_match_rate'] = {
                    'value': rows.matched / rows.finals,
                    'n': rows.finals,
                }
    _add_percentiles(agg, 'live.streaming.eou_final_ms', eou)
    _add_percentiles(agg, 'live.streaming.eou_final_ref_ms', eou_ref)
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
    _add_lookahead_rows(agg, run, engines)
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
    parser.add_argument(
        '--ref',
        type=Path,
        help='directory of ot-parity-ref/v1 files (<recording_id>.json): reference anchoring',
    )
    args = parser.parse_args(argv)
    try:
        run = load_run(args.run)
        truth = json.loads(args.truth.read_text()) if args.truth else None
    except (InputError, OSError, json.JSONDecodeError) as exc:
        print(f'score_live_latency: {exc}', file=sys.stderr)
        return 2
    try:
        doc = score(run, truth, args.ref)
    except InputError as exc:
        print(f'score_live_latency: {exc}', file=sys.stderr)
        return 2
    args.out.write_text(json.dumps(doc, indent=2, sort_keys=True) + '\n')
    if args.hyp_dir:
        args.hyp_dir.mkdir(parents=True, exist_ok=True)
        for name, doc in hypotheses(run).items():
            (args.hyp_dir / f'{name}.json').write_text(json.dumps(doc, indent=2) + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
