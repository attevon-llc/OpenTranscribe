# Celery, queues, brokers and task liveness

Detail moved out of `backend/app/core/CLAUDE.md`.

## Worker fork init and broker sockets

- ⚠️ **`init_worker_process` (`celery_worker_lifecycle.py`) runs inside every forked prefork child,
  against a kill timer.** `worker_process_init` fires from `billiard.pool.Worker.after_fork()`,
  which runs before `on_loop_start()` puts `WORKER_UP`; the parent SIGKILLs any child that misses
  `worker_proc_alive_timeout` and forks a replacement running the same code. A slow step there is a
  self-sustaining fork/kill loop that accepts zero tasks (69,231 kills over 10 h 46 m, issue #631;
  the cause was `huggingface_hub.login()`, whose `whoami()` has no `timeout=`). No network, no locks,
  no model loads in that function; it does not authenticate to the Hub at all.
  `worker_proc_alive_timeout` (`CELERY_PROC_ALIVE_TIMEOUT`, default 30 s) is defence in depth over
  celery's bare 4.0 s, not the fix.
- ⚠️ **That kill timer covers respawns only**, so the absence of `Timed out waiting for UP message`
  in a worker's logs proves nothing: it is armed from `on_process_up` via `hub.call_later`, so the
  initial pool population predates it and a hub blocked in a long callback cannot fire it.
  `preload_models` runs on `worker_ready` in the MainProcess main thread, so any call added there
  must be bounded (`utils/hf_hub_offline.py:load_with_timeout` for a Hub load). It loads no model
  today. Read `init_worker_process`'s `fork init started`/`finished` pairs when the `asynpool` line
  is missing; those come from the child.
- `celery.py` patches `torch.load(weights_only=False)` before any ML import; the ML block is skipped
  when `SKIP_CELERY=true` (test startup and `backend/scripts/celery_pool_healthcheck.py`, a CLI client
  that never runs a task: 7.3 s -> 2.8 s per probe).
- ⚠️ **Redis socket settings let a worker survive a SILENT broker drop (#1144).** kombu passes
  `socket_keepalive=None` (redis-py keepalive OFF), and on a connection error `Channel.close()`
  drains the in-flight BRPOP with a blocking `recv()`; with no `socket_timeout` that wedged the
  MainProcess loop forever (alive, Ready, consuming nothing). `broker_transport_options` sets
  keepalive (+ TCP_USER_TIMEOUT) and a finite `socket_timeout` (`CELERY_REDIS_SOCKET_TIMEOUT`, 30 s,
  well above kombu's 1 s BRPOP wait). Keep the broker's `retry_on_timeout` **False**: its one
  redis-py retry reconnects a dead pubsub socket and re-issues `parse_response(block=True)`, which
  reads with `timeout=None` and re-wedges the loop (reproduced with py-spy).

## Cancellation

`task_cancellation.py` is the per-run cooperative stand-down (#823); `worker_shutdown.py` is the
process-wide one (#809). `stand_down_if_requested(where)` is the one checkpoint every GPU stage
boundary calls (cancel first). The signals are different shapes and must not be merged: shutdown is
one `threading.Event` ("this worker is going away"); cancel is a Redis key naming ONE run
(`transcription_cancel:{task_id}`) resolved through a per-thread `ContextVar`, so cancelling one file
cannot stand down a sibling on the same `--pool=threads` worker. The read fails **open** (unreachable
Redis is not a cancellation); the write reports failure. Outcomes differ: see `app/tasks/CLAUDE.md`.
Stdlib plus lazy Redis, so it stays importable on a CPU-only worker.

## Queue depth

`celery_metrics.queue_snapshot()` is the SINGLE source for `/metrics` and `/api/system/stats` (#892).
kombu shards priority queues into `f"{queue}\x06\x16{prio}"` lists, so a bare `LLEN <queue>`
undercounts; pending depth is the sum over all 10 sub-lists in one pipelined round trip.
`celery_queue_depth` stays pending-only (dashboards depend on it); `celery_queue_reserved` is
unacked-from-the-broker. Autoscale on the sum, which the admin Statistics UI shows via
`services/system/stats_helpers.py:get_queue_depths`. ⚠️ `reserved` excludes orphans: a
transcription-stage `unacked` entry whose run holds no lease counts as `orphaned`, so a killed worker
does not keep autoscaled GPUs up for the 6 h visibility timeout.

## Orphan reaper (`broker_orphans.py`)

Beat `system.reclaim_orphaned_deliveries` (every `BROKER_ORPHAN_SWEEP_INTERVAL_SECONDS`) restores a
dead worker's stage to the head of its queue with kombu's own `QoS.restore_by_tag(leftmost=False)`
(gone from `unacked`, never a 6 h duplicate) and re-dispatches runs whose message is gone too.

- Never act on an `unacked` entry without its three checks: no live lease, older than
  `BROKER_ORPHAN_STALE_SECONDS`/its ETA, not reported by `inspect` as held by a live worker.
- Don't fix slow recovery by lowering `CELERY_VISIBILITY_TIMEOUT`: Redis has no per-message lease,
  so a lower value re-runs every long live task.
- ⚠️ A run being cancelled (`CANCELLING`/`cancellation_requested`) still has an `in_progress` Task
  row, so `transcription_retry.run_status` reports `"cancelled"`: the reaper discards its delivery
  and `recover_lost_run` never re-dispatches it. `reconcile_cancellation` resolves the file.
- Non-stage deliveries have no lease: restored only after `BROKER_ORPHAN_UNTRACKED_STALE_SECONDS`
  past delivery/ETA with no live holder and no `task_replay` heartbeat, capped by
  `BROKER_ORPHAN_MAX_REQUEUES`; a `task_replay`-recorded one is discarded (that sweep re-sends it).
- ⚠️ `read_queued_run_ids` measures the stage lists first (`LLEN` + `MEMORY USAGE`) and returns
  `None` ("cannot tell", no run judged lost) above `QUEUE_SCAN_MAX_ENTRIES` (20,000) or
  `QUEUE_SCAN_MAX_BYTES` (64 MB). Never go back to an unconditional `LRANGE 0 -1`: a 15 GB backlog
  was once copied into the cpu-worker every 60 s.

## Task replay and liveness

- **Every user-triggered (`CPUPriority.USER_TRIGGERED`) and `download.*` task is classified** (#1159):
  on `task_replay.REPLAYABLE_TASKS`, or in `_USER_TASKS_NOT_REPLAYED`
  (`tests/unit/jobs/test_lost_task_replay.py`) with a written reason; a new task fails the guard until
  decided. Replay needs no `acks_late` (it re-sends from its own heartbeat record; `acks_late` would
  add redelivery as a second path to the same duplicate). A task goes on the list only with a test
  that runs it twice (`test_user_task_replay_idempotence.py`); unsure means NOT replayable.
- The non-trivial ones make their side effect idempotent: the speaker merge stamps `merged_from` on
  the averaged voiceprint in the same write; the speaker update's matching pass skips a row its
  same match already labeled (`speaker_update._carries_this_match`); the playlist claims each
  download with one conditional UPDATE before it sends it (task id, due time and download options in
  `metadata_raw`). A claim lost before its send is re-sent by `system.health_check` under the same
  task id once `PLAYLIST_DISPATCH_GRACE_SECONDS` past due; `youtube_processing._starts_claimed_download`
  starts only one delivery per id.
- A download has no Task row: its liveness is a `task_liveness` lease keyed
  `download_run_id(file_uuid)` (`run_heartbeat(..., chained=False)`), and
  `identify_stuck_downloading_files` recovers a DOWNLOADING file only when that lease is DEAD. A
  delivery lost after the claim (`download_started`) but before DOWNLOADING is re-sent by the same
  finder under a NEW id. Accepted bounds: overlapping downloads of one file share the lease; a lost
  Celery-retry message leaves the file in DOWNLOADING up to `TRANSCRIPTION_QUEUE_MAX_WAIT` (7 days).
- `task_liveness.run_heartbeat` hands the run back as **queued** only on a normal return, a Celery
  `Retry` or `Reject(requeue=True)`. Any other exit leaves it DEAD; a cold-shutdown `SystemExit` is
  deliberately NOT handed back. On billiard 4.3.0 the cancel ACKED a running `acks_late` task and a
  "queued" marker hid the lost run for a week; billiard >= 4.3.1 (pinned) reports the job lost so
  Celery requeues it, and `broker_orphans.read_queued_run_ids` keeps the reaper from re-dispatching
  it. Pinned by `unit/tooling/test_billiard_shutdown_is_not_acked.py` and the live cold-shutdown test.

## API process and metrics

- The API runs `UVICORN_WORKERS` processes (default 2; `backend/scripts/api-start.sh`). Everything
  described as per process (pool, `UVICORN_LIMIT_CONCURRENCY`, threadpool, per-user WebSocket cap,
  settings cache) is multiplied by it. Connection budget: `(DB_POOL_SIZE + DB_MAX_OVERFLOW + 1
  readiness) x UVICORN_WORKERS` against `PG_MAX_CONNECTIONS` (`test_db_connection_budget.py`).
- `metrics_multiprocess.py`: with more than one worker the script sets `PROMETHEUS_MULTIPROC_DIR`
  and `/metrics` renders `MultiProcessCollector` on a fresh registry. Every `Gauge` declares
  `multiprocess_mode` (`livesum` per-process, `mostrecent` scrape-refreshed, `set` only), no custom
  collector on the default registry, dead workers' `live*` files swept at import. Pinned by
  `test_gauge_multiprocess_modes.py`. Dev runs one process, tests the plain registry.
- `db_metrics` per-request counting stores a **mutable dict** in a ContextVar:
  `BaseHTTPMiddleware` runs `call_next` in a child task, so re-`set()` would not propagate back.
