"""The common stage taxonomy of plan section 4.5, as data.

The two architectures name stages differently, so each paper stage maps to a pair of
``file_pipeline_timing`` columns (the app's per-file timestamps, migration ``v360``; every pipeline
version fills them) and to the engine's ``StageName`` keys (``engine/crates/ot-engine-core/src/
stage.rs``: queue, fetch, decode, vad, asr, diarization, embed, assemble, redact).

v0.7.0 has no separate VAD, ASR and diarization timestamps in that table: the GPU task is one
interval (``gpu_received_ms`` to ``gpu_end_ms``) and diarization runs in a parallel chain, so the
paper's ``gpu_task`` row covers all three there and the engine rows are summed over the same three
keys for the comparison. Stage sums can exceed wall time because of that parallelism; figures show the
critical path and the busy time separately.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Stage:
    """One stage of the common taxonomy: the app's timestamp columns and the engine's stage names."""

    name: str
    start_column: str
    end_column: str
    engine_stages: tuple[str, ...]


STAGES: tuple[Stage, ...] = (
    Stage(
        'ingest_decode', 'dispatch_timestamp_ms', 'preprocess_end_ms', ('queue', 'fetch', 'decode')
    ),
    Stage('gpu_task', 'gpu_received_ms', 'gpu_end_ms', ('vad', 'asr', 'diarization', 'embed')),
    Stage('post_process', 'postprocess_received_ms', 'postprocess_end_ms', ('assemble',)),
    Stage('indexing', 'search_index_start_ms', 'search_index_end_ms', ()),
)
#: Derived durations the app stores (``file_pipeline_timing``), reported beside the stages.
DERIVED_COLUMNS = ('user_perceived_duration_ms', 'fully_indexed_duration_ms')
#: Every column a pass records for a file, so the raw row is kept without its unrelated fields.
RECORDED_COLUMNS: tuple[str, ...] = tuple(
    dict.fromkeys(
        [c for s in STAGES for c in (s.start_column, s.end_column)]
        + [*DERIVED_COLUMNS, 'completion_notified_ms']
    )
)


def v070_stage_seconds(row_ms: Mapping[str, int | None]) -> dict[str, float]:
    """Stage seconds from one ``file_pipeline_timing`` row; a stage with a missing end is omitted."""
    out: dict[str, float] = {}
    for stage in STAGES:
        start, end = row_ms.get(stage.start_column), row_ms.get(stage.end_column)
        if start is not None and end is not None and end >= start:
            out[stage.name] = (end - start) / 1000
    return out
