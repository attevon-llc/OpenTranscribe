"""A soak's numbers from the app's own database: pipeline timing rows and stage records.

Read-only and bounded. Rows are listed in keyset pages (never OFFSET) and the stage records of a
page are fetched with ONE query for the whole page, never one per file. ``file_pipeline_timing``
rows exist only when the backend and workers ran with ``ENABLE_BENCHMARK_TIMING=true``
(``docs-site/docs/developer-guide/performance-testing.md``); an empty window is therefore returned as such and the report
fails on it.
"""

from __future__ import annotations

from typing import Any

from . import client
from .target import AppTarget

PAGE = 500
MAX_ROWS = 200_000
TIMING_COLUMNS = (
    'task_id',
    'file_id',
    'created_ms',
    'completion_ms',
    'dispatch_ms',
    'perceived_ms',
    'indexed_ms',
    'audio_s',
    'error_ms',
    'retries',
    'upload_ms',
    'cursor',
)
STAGE_COLUMNS = ('task_id', 'stage', 'source', 'outcome', 'duration_ms', 'audio_s')
TIMING_SQL = """
SELECT t.task_id, t.file_id, floor(extract(epoch from t.created_at) * 1000)::bigint,
       t.completion_notified_ms, t.dispatch_timestamp_ms, t.user_perceived_duration_ms,
       t.fully_indexed_duration_ms, t.audio_duration_s, t.pipeline_error_end_ms, t.retry_count,
       floor(extract(epoch from m.upload_time) * 1000)::bigint, t.created_at::text
FROM file_pipeline_timing t LEFT JOIN media_file m ON m.id = t.file_id
WHERE t.created_at >= to_timestamp((:'lo')::float8 / 1000)
  AND t.created_at < to_timestamp((:'hi')::float8 / 1000)
  AND (t.created_at, t.task_id) > ((:'ca')::timestamptz, :'tid')
ORDER BY t.created_at, t.task_id
LIMIT (:'page')::int
"""
# pipeline_stage_record arrived after v0.6.x; an older release under test has only the timing table.
STAGE_TABLE_SQL = "SELECT to_regclass('public.pipeline_stage_record') IS NOT NULL"
STAGE_SQL = """
SELECT task_id, stage, source, outcome, duration_ms, audio_seconds
FROM pipeline_stage_record
WHERE task_id = ANY(string_to_array(:'ids', ','))
"""
COUNT_SQL = """
SELECT status, count(*) FROM media_file
WHERE upload_time >= to_timestamp((:'lo')::float8 / 1000)
  AND upload_time < to_timestamp((:'hi')::float8 / 1000)
GROUP BY status
"""
FAILED_SQL = """
SELECT id, filename, status, COALESCE(error_category, ''), COALESCE(last_error_message, '')
FROM media_file
WHERE status IN ('error', 'failed', 'cancelled')
  AND upload_time >= to_timestamp((:'lo')::float8 / 1000)
  AND upload_time < to_timestamp((:'hi')::float8 / 1000)
  AND id > (:'after')::int
ORDER BY id LIMIT (:'page')::int
"""
IMPORT_ERROR_SQL = """
SELECT f.id, f.filename, COALESCE(f.error_message, '')
FROM watch_source_file f JOIN watch_source s ON s.id = f.source_id
WHERE s.uuid::text = :'src' AND f.status = 'error' AND f.id > (:'after')::int
ORDER BY f.id LIMIT (:'page')::int
"""


def _num(text: str) -> float | None:
    return float(text) if text not in ('', None) else None


def _timing_row(raw: list[str]) -> dict[str, Any]:
    row: dict[str, Any] = dict(zip(TIMING_COLUMNS, raw, strict=True))
    for key in TIMING_COLUMNS[2:11]:
        row[key] = _num(row[key])
    return row


def _stage_row(raw: list[str]) -> dict[str, Any]:
    row: dict[str, Any] = dict(zip(STAGE_COLUMNS, raw, strict=True))
    row['duration_ms'], row['audio_s'] = _num(row['duration_ms']), _num(row['audio_s'])
    return row


def has_stage_table(target: AppTarget) -> bool:
    """Whether this release records per-stage timings (``pipeline_stage_record``)."""
    return client.psql(target, STAGE_TABLE_SQL)[0][0] == 't'


def timing_pages(
    target: AppTarget, lo_ms: int, hi_ms: int, with_stages: bool = True
) -> tuple[list[dict], list[dict]]:
    """Every timing row created in the window, with the stage records of those tasks."""
    timing: list[dict[str, Any]] = []
    stages: list[dict[str, Any]] = []
    cursor, tid = '-infinity', ''
    while len(timing) < MAX_ROWS:
        raw = client.psql(
            target, TIMING_SQL, lo=str(lo_ms), hi=str(hi_ms), ca=cursor, tid=tid, page=str(PAGE)
        )
        page = [_timing_row(r) for r in raw]
        if page and with_stages:
            ids = ','.join(r['task_id'] for r in page)
            stages += [_stage_row(r) for r in client.psql(target, STAGE_SQL, ids=ids)]
        if page:
            timing += page
            cursor, tid = page[-1]['cursor'], page[-1]['task_id']
        if len(page) < PAGE:
            break
    else:
        raise RuntimeError(f'more than {MAX_ROWS} timing rows in the window; narrow it')
    return timing, stages


def _keyset(target: AppTarget, sql: str, **variables: str) -> list[list[str]]:
    rows: list[list[str]] = []
    after = '0'
    while len(rows) < MAX_ROWS:
        page = client.psql(target, sql, after=after, page=str(PAGE), **variables)
        rows += page
        if len(page) < PAGE:
            break
        after = page[-1][0]
    return rows


def fetch_window(target: AppTarget, lo_ms: int, hi_ms: int, source: str) -> dict[str, Any]:
    """Timing rows, stage records, media counts by status and failure reasons for a window."""
    stage_table = has_stage_table(target)
    timing, stages = timing_pages(target, lo_ms, hi_ms, with_stages=stage_table)
    counts = client.psql(target, COUNT_SQL, lo=str(lo_ms), hi=str(hi_ms))
    failed = _keyset(target, FAILED_SQL, lo=str(lo_ms), hi=str(hi_ms))
    imports = _keyset(target, IMPORT_ERROR_SQL, src=source)
    return {
        'window_ms': [lo_ms, hi_ms],
        'timing': timing,
        'stages': stages,
        'stage_table': stage_table,
        'media_counts': {status: int(n) for status, n in counts},
        'failures': [
            {'path': r[1], 'status': r[2], 'reason': ' '.join(x for x in r[3:] if x)}
            for r in failed
        ]
        + [{'path': r[1], 'status': 'import_error', 'reason': r[2]} for r in imports],
    }
