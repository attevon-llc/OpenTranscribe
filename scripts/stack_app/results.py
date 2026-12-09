"""Pure logic of the stack drivers: hypotheses from stored segments, job timings, batch summary."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

TERMINAL = ('completed', 'error', 'failed', 'cancelled')


def words_from_segments(
    segments: Sequence[Sequence[str]],
) -> tuple[list[dict[str, Any]], int]:
    """Words (``ot-parity-hyp/v1`` rows) and the count of timed ones from stored segments.

    Each segment is ``(words_json, start_time, end_time, text)`` as the database returns it. A
    word is timed when its start and end are numbers and the end is not before the start; a segment
    without word rows contributes its text split on spaces, untimed.
    """
    words: list[dict[str, Any]] = []
    timed = 0
    for words_json, _start, _end, text in segments:
        stored = json.loads(words_json) if words_json != 'null' else None
        if not stored:
            words.extend(_untimed(t) for t in text.split())
            continue
        for w in stored:
            start, end = w.get('start'), w.get('end')
            ok = isinstance(start, int | float) and isinstance(end, int | float) and end >= start
            timed += int(ok)
            words.append(
                {
                    'w': w.get('word', w.get('text', '')),
                    'start': start if ok else None,
                    'end': end if ok else None,
                    'speaker': None,
                    'p': w.get('probability', w.get('score')),
                }
            )
    return words, timed


def _untimed(token: str) -> dict[str, Any]:
    return {'w': token, 'start': None, 'end': None, 'speaker': None, 'p': None}


def _ts(value: str) -> datetime:
    return datetime.fromisoformat(value)


def derive_times(
    job: Mapping[str, Any], stage_records: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Queue wait, upload-to-done wall and real-time factors of one completed job.

    ``job`` holds ``upload_time``, ``completed_at`` and ``duration`` (strings from the database);
    ``stage_records`` are the API's stage timing rows (``stage``, ``duration_ms``, ``started_at``).
    Queue wait is the first stage's start minus the upload; ``rtfx`` is audio over upload-to-done,
    ``asr_rtfx`` audio over the asr stage alone.
    """
    out: dict[str, Any] = {'stages_ms': {r['stage']: r['duration_ms'] for r in stage_records}}
    starts = [_ts(r['started_at']) for r in stage_records if r.get('started_at')]
    out['first_stage'] = min(starts).isoformat() if starts else None
    upload = _ts(job['upload_time'])
    out['queue_wait_s'] = (min(starts) - upload).total_seconds() if starts else None
    out['upload_to_done_s'] = (_ts(job['completed_at']) - upload).total_seconds()
    duration = float(job['duration'])
    out['rtfx'] = round(duration / out['upload_to_done_s'], 1)
    asr = out['stages_ms'].get('asr')
    out['asr_rtfx'] = round(duration / (asr / 1000), 1) if asr else None
    return out


def select_train(rows: Sequence[Mapping[str, str]], n: int, offset: int) -> list[Mapping[str, str]]:
    """``n`` AMI train meetings sorted by id, starting at ``offset`` (the batch background set)."""
    train = sorted(
        (r for r in rows if r['dataset'] == 'ami' and r['split'] == 'train'),
        key=lambda r: r['meeting_id'],
    )
    return train[offset : offset + n]


def batch_summary(tag: str, rows: Sequence[Sequence[str]]) -> dict[str, Any]:
    """Throughput of uploaded files from database rows.

    Row columns: filename, duration, upload_time, task_started_at, completed_at, status. Wall is
    the first completed file's upload to the last completion; throughput is audio seconds over wall.
    """
    done = [r for r in rows if r[5] == 'completed' and r[4]]
    base: dict[str, Any] = {
        'tag': tag,
        'files': len(rows),
        'completed': len(done),
        'statuses': sorted({r[5] for r in rows}),
    }
    if not done:
        return base
    first = min(_ts(r[2]) for r in done)
    last = max(_ts(r[4]) for r in done)
    wall = (last - first).total_seconds()
    audio = sum(float(r[1] or 0) for r in done)
    per = sorted((_ts(r[4]) - _ts(r[2])).total_seconds() for r in done)
    return {
        **base,
        'audio_s': round(audio, 1),
        'wall_s': round(wall, 1),
        'throughput_x_realtime': round(audio / wall, 1) if wall else None,
        'first_upload': first.isoformat(),
        'last_completed': last.isoformat(),
        'upload_to_done_s_p50': per[len(per) // 2],
        'upload_to_done_s_max': per[-1],
    }
