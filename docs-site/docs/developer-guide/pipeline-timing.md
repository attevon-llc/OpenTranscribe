---
title: Pipeline timing
description: Record and read per-stage wall-clock markers for the upload and transcription pipeline, with queries and benchmark recipes.
---

The upload and transcription pipeline can record a wall-clock marker at every stage boundary, so
a slow file can be attributed to a stage. It is off by default. Set `ENABLE_BENCHMARK_TIMING=true`
in `.env` and run `./opentr.sh restart-backend`; with the flag off every call below is a no-op.

Every instrumented site calls one module, `backend/app/utils/benchmark_timing.py`:

- `mark(task_id, name)` writes one marker to the Redis hash `benchmark:{task_id}`.
- `stage(task_id, name)` is a context manager that writes `<name>_start` and `<name>_end`.
- `mark_many(task_id, {...})` writes several markers in one round trip.
- `set_context(task_id, {...})` attaches metadata such as `file_size_bytes` or `audio_duration_s`.
- `capture_queue_depth(task_id)` records the queue lengths and the in-flight count at dispatch.
- `mark_cold_start(task_id, worker_key)` records whether the task was the first on its worker.
- `fetch_all(task_id)` reads everything back.

Values are UNIX epoch seconds as strings; a duration is a subtraction. The Redis hash lives for
24 hours. When post-processing ends, `record_pipeline_timing` in
`backend/app/services/transcription/pipeline_timing_service.py` writes one row to the `file_pipeline_timing`
table, which has one epoch-millisecond column per marker. The columns of `FilePipelineTiming` in
`backend/app/models/pipeline_timing.py` are the marker reference: a marker with no column there
is not kept.

Two durations are derived by `build_row_payload` in the same service:

- `user_perceived_duration_ms`: from the HTTP request (or, without one, the dispatch) to the
  completion notification. This is the headline number.
- `fully_indexed_duration_ms`: from the same start to the last of the search-index, speaker,
  waveform, clustering, summary and post-processing end markers, when the file is fully
  searchable.

An administrator reads the data through `GET /api/admin/timing/{task_id}` (one task, Redis and
Postgres merged), `GET /api/admin/timing` and `GET /api/admin/timing-summary/recent`, or with SQL
on `file_pipeline_timing`. An empty table means the flag was off while the files ran.

## Queries and recipes

The marker set is the columns of `FilePipelineTiming` in `backend/app/models/pipeline_timing.py` (Redis
key plus `_ms`), grouped by stage in the order the code sets them: client hash and put, API ingress
(which markers appear depends on the `http_flow`: `legacy`, `presigned` or `url`; none on a reprocess),
preprocess, GPU or engine, postprocess, `completion_notified`, then the fire-and-forget enrichment
(`search_index_*`, `speaker_upsert_*`, `waveform_*`). The `VRAMProfiler` writes a separate
`gpu:profile:{task_id}` blob with per-phase sub-timings and VRAM deltas.

### Reading the data

```bash
redis-cli -h localhost -p 6379 HGETALL benchmark:<task_id>      # live hash, 24 h TTL
curl -H "Authorization: Bearer <admin token>" http://localhost:5174/api/admin/timing/<task_id>
curl -H "Authorization: Bearer <admin token>" "http://localhost:5174/api/admin/timing-summary/recent?limit=50"
```

```sql
-- p50/p95 user-perceived wall-clock over the last 24 hours
SELECT percentile_cont(0.5)  WITHIN GROUP (ORDER BY user_perceived_duration_ms) / 1000.0 AS p50_s,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY user_perceived_duration_ms) / 1000.0 AS p95_s,
       count(*) AS n
FROM file_pipeline_timing
WHERE created_at > now() - interval '24 hours' AND user_perceived_duration_ms IS NOT NULL;

-- Steady state only: drop first-on-worker outliers
SELECT avg(user_perceived_duration_ms / 1000.0) AS avg_s, count(*) AS n
FROM file_pipeline_timing
WHERE gpu_worker_cold = 'false' AND created_at > now() - interval '24 hours';
```

### Benchmarking recipes

- A single reprocess: `python scripts/bench/benchmark_e2e.py --file-uuid <uuid> --detailed`.
- A fresh upload, ingress to indexed: `python scripts/bench/benchmark_e2e.py --mode upload --fixture-file <f> --iterations 3 --detailed`.
  Each iteration creates a new file; the `file_pipeline_timing` rows are found by the `file_uuid` in the CSV.
- Contention: `python scripts/bench/benchmark_concurrent_uploads.py --fixture-file <f> --n 8` uploads in parallel
  and reads p50/p95 per stage; head-of-line blocking shows in the queue rows.
- Regression guard: record a baseline with the pre-change code, rerun the same fixture after each change and
  diff. The targeted stage should move and every other stage stay within 10%.

### Interpretation notes

- `user_perceived_duration_ms` is the headline number; `fully_indexed_duration_ms` is the secondary one
  (search and enrichment can lag completion by 1-5 s, far more under load).
- The first task after a worker restart carries a model-load penalty: filter with `cpu_worker_cold = 'false'
  AND gpu_worker_cold = 'false'` for steady state. Containers share the host clock, so cross-process
  timestamps subtract directly.
- Reprocess runs have no HTTP markers; the headline falls back to `completion_notified - dispatch_timestamp`.

### Debugging

- No Redis hash: check `ENABLE_BENCHMARK_TIMING=true` in `.env` and that the container was restarted since.
- Hash present but no `file_pipeline_timing` row: look for `Failed to persist pipeline timing row` in the logs.
- Markers in Redis but not in the CSV: `calculate_stages` in `scripts/bench/benchmark_e2e.py` must be current.
