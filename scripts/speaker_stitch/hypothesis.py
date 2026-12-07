"""Load hypotheses for scoring: RTTM, engine/app transcript JSON, or a live event log.

Live log: JSON lines (or one JSON array) of protocol v1 events from
``docs/design/v080_opt_wave4_plan.md`` section 3.4 (``turn``, ``speaker``, ``speaker_relabel``;
``t`` is session seconds). Each record may be the bare event or a wrapper holding it under
``event`` (the ``ot-live-run/v1`` per-event records of ``ot-live-sim``). Session seconds are
compared to reference time directly, so the simulator must stream the file from sample 0.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .clips import merge_intervals, read_reference, subtract_intervals

Turn = tuple[float, float, str]


@dataclass
class LiveLog:
    """Everything the scorer needs from a live session."""

    turns: list[Turn]
    speaker_events: list[tuple[str, float, float | None]] = field(default_factory=list)
    relabels: list[tuple[float, str, str]] = field(default_factory=list)


def _label(value: Any) -> str | None:
    if isinstance(value, dict):
        for key in ('label', 'name', 'id', 'uuid'):
            if value.get(key) not in (None, ''):
                return str(value[key])
        return None
    return None if value in (None, '') else str(value)


def load_transcript(path: Path) -> list[Turn]:
    """Speaker turns from an app/engine transcript JSON (segment level).

    Accepts a list of segments or an object holding ``segments``/``turns`` (also under
    ``transcript``). A segment needs ``start``, ``end`` and a speaker in ``speaker``,
    ``speaker_label`` or ``speaker_id`` (a string, number or an object with a label/name/id).
    """
    data = json.loads(path.read_text())
    if isinstance(data, dict):
        data = data.get('transcript', data)
    segments = data if isinstance(data, list) else data.get('segments') or data.get('turns')
    if not isinstance(segments, list):
        raise ValueError(f'{path}: no segments list found')
    turns: list[Turn] = []
    for seg in segments:
        spk = next(
            (
                _label(seg.get(k))
                for k in ('speaker', 'speaker_label', 'speaker_id')
                if _label(seg.get(k))
            ),
            None,
        )
        start = seg.get('start', seg.get('start_time'))
        end = seg.get('end', seg.get('end_time'))
        if spk is not None and start is not None and end is not None:
            turns.append((float(start), float(end), spk))
    return turns


def _events(path: Path) -> list[dict[str, Any]]:
    text = path.read_text().strip()
    rows = (
        json.loads(text)
        if text.startswith('[')
        else [json.loads(x) for x in text.splitlines() if x]
    )
    return [r['event'] if isinstance(r.get('event'), dict) else r for r in rows]


def load_live(path: Path) -> LiveLog:
    """Parse a live event log; speaker numbers are resolved through ``speaker_relabel`` chains.

    Final (non-provisional) turns win; provisional turns only fill spans no final turn covers.
    """
    events = sorted(_events(path), key=lambda e: e.get('seq', 0))
    relabel_map: dict[str, str] = {}
    log = LiveLog(turns=[])
    final: list[Turn] = []
    provisional: list[Turn] = []
    for ev in events:
        kind = ev.get('type')
        if kind == 'turn' and ev.get('speaker') is not None:
            turn = (float(ev['start']), float(ev['end']), str(ev['speaker']))
            (provisional if ev.get('provisional') else final).append(turn)
        elif kind == 'speaker':
            fh = ev.get('first_heard')
            log.speaker_events.append(
                (str(ev['speaker']), float(ev.get('t', 0.0)), None if fh is None else float(fh))
            )
        elif kind == 'speaker_relabel':
            relabel_map[str(ev['from'])] = str(ev['to'])
            log.relabels.append((float(ev.get('t', 0.0)), str(ev['from']), str(ev['to'])))

    def resolve(label: str) -> str:
        seen = {label}
        while label in relabel_map and relabel_map[label] not in seen:
            label = relabel_map[label]
            seen.add(label)
        return label

    covered = merge_intervals([(s, e) for s, e, _ in final])
    turns = list(final)
    for s, e, spk in provisional:
        turns.extend((a, b, spk) for a, b in subtract_intervals([(s, e)], covered))
    log.turns = [(s, e, resolve(spk)) for s, e, spk in turns]
    log.speaker_events = [(resolve(spk), t, fh) for spk, t, fh in log.speaker_events]
    return log


def load_hypothesis(path: Path, fmt: str = 'auto') -> tuple[list[Turn], LiveLog | None]:
    """Load ``path`` as ``rttm``, ``transcript`` or ``live``; ``auto`` guesses from the file."""
    if fmt == 'auto':
        if path.suffix == '.rttm':
            fmt = 'rttm'
        elif path.suffix == '.jsonl':
            fmt = 'live'
        else:
            head = json.loads(path.read_text())
            rows = head if isinstance(head, list) else []
            fmt = (
                'live'
                if rows and isinstance(rows[0], dict) and ('type' in rows[0] or 'event' in rows[0])
                else 'transcript'
            )
    if fmt == 'rttm':
        return read_reference(path), None
    if fmt == 'transcript':
        return load_transcript(path), None
    log = load_live(path)
    return log.turns, log
