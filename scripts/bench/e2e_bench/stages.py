"""Collect Redis timing/VRAM data for a task and derive stage durations and gaps."""

import json
from typing import cast

import redis


def collect_benchmark_data(r: redis.Redis, task_id: str) -> dict:
    """Collect all benchmark timing data from Redis.

    The hash carries descriptive markers alongside the timestamps (``whisper_model`` for
    one), so anything non-numeric is kept as text instead of failing the whole run.
    """
    key = f'benchmark:{task_id}'
    raw = r.hgetall(key)
    data: dict = {}
    for raw_name, raw_value in raw.items():
        name = raw_name.decode() if isinstance(raw_name, bytes) else raw_name
        value = raw_value.decode() if isinstance(raw_value, bytes) else raw_value
        try:
            data[name] = float(value)
        except ValueError:
            data[name] = value
    return data


def collect_vram_data(r: redis.Redis, task_id: str) -> dict | None:
    """Collect VRAM profiler data from Redis."""
    key = f'gpu:profile:{task_id}'
    raw = r.get(key)
    if raw:
        return cast(dict | None, json.loads(raw))
    return None


#: ``(stage name, start marker, end marker)``: the duration is end - start when both markers exist.
_INGRESS_SPANS = (
    ('client_hash_duration', 'client_hash_start', 'client_hash_end'),
    ('http_read_duration', 'http_request_received', 'http_read_complete'),
    ('http_validation_duration', 'http_read_complete', 'http_validation_end'),
    ('minio_put_duration', 'minio_put_start', 'minio_put_end'),
    ('thumbnail_duration', 'thumbnail_start', 'thumbnail_end'),
    ('db_commit_duration', 'db_commit_start', 'db_commit_end'),
    ('http_total_duration', 'http_request_received', 'http_response_end'),
)
_PREPROCESS_SPANS = (
    ('dispatch_to_preprocess_prerun', 'dispatch_timestamp', 'preprocess_task_prerun'),
    ('preprocess_body_duration', 'preprocess_task_prerun', 'preprocess_end'),
    ('preprocess_duration', 'dispatch_timestamp', 'preprocess_end'),
)
_GPU_SPANS = (
    ('preprocess_to_gpu_gap', 'preprocess_end', 'gpu_received'),
    ('gpu_duration', 'gpu_received', 'gpu_end'),
)
_POSTPROCESS_SPANS = (
    ('gpu_to_postprocess_gap', 'gpu_end', 'postprocess_received'),
    ('postprocess_duration', 'postprocess_received', 'postprocess_end'),
)
_ASYNC_ENRICHMENT = (
    'search_index',
    'search_index_chunks',
    'speaker_upsert',
    'waveform',
    'clustering',
    'summary',
)
_ASYNC_END_MARKERS = (
    'search_index_chunks_end',
    'search_index_end',
    'speaker_upsert_end',
    'waveform_end',
    'clustering_end',
    'summary_end',
    'post_end',
)
_LEGACY_TOTALS = (
    ('total_dispatch_to_gpu_end', 'dispatch_timestamp', 'gpu_end'),
    ('total_dispatch_to_postprocess', 'dispatch_timestamp', 'postprocess_received'),
)


def _add_spans(
    stages: dict[str, float], data: dict, spans: tuple[tuple[str, str, str], ...]
) -> None:
    """Add ``end - start`` for each span whose two markers are both present."""
    for name, start_key, end_key in spans:
        start = data.get(start_key)
        end = data.get(end_key)
        if start and end:
            stages[name] = end - start


def _add_checked_pairs(stages: dict[str, float], data: dict, names: tuple[str, ...]) -> None:
    """Add ``<name>_start``..``<name>_end`` durations, skipping pairs that run backwards."""
    for name in names:
        start = data.get(f'{name}_start')
        end = data.get(f'{name}_end')
        if start and end and end >= start:
            stages[f'{name}_start__to__{name}_end'] = end - start


def calculate_stages(data: dict) -> dict:
    """Calculate stage durations and inter-stage gaps.

    Covers every marker added by the Phase 1 timing audit plan plus the five
    original markers (dispatch_timestamp, preprocess_end, gpu_received,
    gpu_end, postprocess_received). Missing markers are simply skipped so the
    legacy reprocess flow (which only populates the original five) still
    reports clean numbers.
    """
    stages: dict[str, float] = {}

    # Stage 0-8: client + API ingress
    _add_spans(stages, data, _INGRESS_SPANS)

    # Stage 9-10: queue wait + preprocess
    _add_spans(stages, data, _PREPROCESS_SPANS)
    _add_checked_pairs(stages, data, ('media_download', 'ffmpeg', 'metadata', 'temp_upload'))

    # Stage 11-12: GPU
    gpu_prerun = data.get('gpu_task_prerun')
    gpu_recv = data.get('gpu_received')
    _add_spans(stages, data, _GPU_SPANS[:1])
    if gpu_prerun and gpu_recv:
        stages['gpu_prerun_skew'] = abs(gpu_prerun - gpu_recv)
    _add_spans(stages, data, _GPU_SPANS[1:])
    _add_checked_pairs(stages, data, ('gpu_audio_load',))

    # Stage 13-14: postprocess
    _add_spans(stages, data, _POSTPROCESS_SPANS)

    # Stage 16: user-perceived done
    perceived_start = data.get('http_request_received') or data.get('dispatch_timestamp')
    completion = data.get('completion_notified')
    if perceived_start and completion:
        stages['user_perceived_duration'] = completion - perceived_start

    # Stage 17-22: async enrichment
    _add_checked_pairs(stages, data, _ASYNC_ENRICHMENT)

    # Stage 21: fully indexed done
    async_ends = [v for k in _ASYNC_END_MARKERS if (v := data.get(k)) is not None]
    if perceived_start and async_ends:
        stages['fully_indexed_duration'] = max(async_ends) - perceived_start

    # Legacy totals kept for back-compat with older CSVs
    _add_spans(stages, data, _LEGACY_TOTALS)

    return stages
