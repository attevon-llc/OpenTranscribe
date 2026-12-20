# Queues, routing, worker pools

Moved from `backend/app/tasks/CLAUDE.md`.

- Queues (`core/queues.py:CeleryQueues`): `gpu`, `cpu`, `download`, `nlp`, `embedding`,
  `utility`, `redaction`, plus dynamic `cloud-asr`, `engine`.
  **`task_create_missing_queues=False`** — a queue-name typo raises at
  dispatch instead of creating a phantom queue. **Every registered task needs a
  `task_routes` entry**, or an entry in `celery_routing.py:INTENTIONALLY_UNROUTED_TASKS` with a
  written reason (call-time routing only) — `tests/unit/core/test_task_routes_complete.py` fails
  otherwise (issue #1268); `celery._validate_task_routes()` logs the same check at worker startup.
  **Never put `queue=` in a task decorator**: Celery merges the route UNDER the task's own
  options, so a decorator queue silently overrides `task_routes` (the same test forbids it).
- ⚠️ **A valid route is not a drained route, and `--lite` is where they diverge.**
  `deploy/compose/docker-compose.lite.yml` scales BOTH `gpu` consumers (`celery-worker`,
  `celery-worker-gpu-scaled`) to `replicas: 0`, so anything pinned to `gpu` there is
  published into a queue nothing drains — no error, no retry, and the API has already
  answered 200 (issue #865, and issue #584 for one earlier instance of the same shape).
  The speaker tasks that PREFER a GPU but are correct without one are
  listed once as `celery_routing.py:GPU_PREFERRED_TASKS` and routed through
  `queues.gpu_preferred_queue()`, which resolves to `cpu` when `DEPLOYMENT_MODE=lite`
  (the lite overlay sets that on **every** service, and routing is decided by the
  publisher). The reroute costs only speed.
  The post stage is published with an explicit queue (`pipeline_plan.post_stage_queue`),
  so a cloud detector lands on `cloud-asr`, which lite staffs. **Lite has no local speaker
  detection and no local transcription (#1228)**: the plan never produces `inline_local` /
  `post_stage_local` there (a stored local choice plans `execution: none` with its blocking
  issue), dispatch refuses it with the fixed sentence before any task row, `post_stage_queue`
  refuses this server's engine instead of resolving to `cpu` (the old rediarize-on-CPU
  route), and `rediarize_task(engine="local")` refuses at its top as defence in depth. Voiceprints still run on `cpu` (`embedding_stage`) after
  every cloud detector. `rediarize` runs on the `engine` queue (it calls the engine and holds no
  GPU slot, like `transcription.engine_job`); it is no longer in `GPU_PREFERRED_TASKS`.
  `tests/unit/transcription/test_lite_dispatch_refusals.py` pins the dispatch half.
  `tests/unit/transcription/test_lite_mode_queue_consumers.py` derives the lite consumer set
  from the compose files and fails on any new route into a dead queue; an exemption
  there requires a written reason.
  This is deliberately NOT the live `inspect().active_queues()` probe that
  `core/queues.py` uses — that costs a broker broadcast on interactive
  request paths, and a full deployment whose GPU worker is momentarily down is an
  outage where queueing is the *correct* behaviour, not a case for silent CPU
  downgrade.
- Priorities are **per-queue** (`GPUPriority.X` is unrelated to `CPUPriority.X`); the scheme
  is documented in the comment block above `task_queues` in `core/celery.py`.
- ⚠️ **Not every worker runs `--pool=threads`, and assuming so cost issue #631 an entire
  investigation.** Only the GPU family (`GPU_WORKER_POOL`), `celery-redaction`
  (`REDACTION_WORKER_POOL`) and the gpu-scale worker (`GPU_SCALE_POOL`) default to threads.
  **Five services pass no `--pool=` flag and are therefore PREFORK** —
  `celery-download-worker`, `celery-cpu-worker`, `celery-cloud-asr-worker`,
  `celery-nlp-worker`, `celery-embedding-worker` — so `worker_process_init` **does** fire on
  them, once per forked child. Logging is still wired via `setup_logging` (which covers both
  pool types); `worker_process_init` is not where you put logging setup.
  **Anything you add to `core/celery_worker_lifecycle.py:init_worker_process` runs inside a fork against
  `worker_proc_alive_timeout`** — overrun it and the child is SIGKILLed before it signals UP,
  its replacement runs the same code, and the worker enters a fork/kill loop that consumes
  zero tasks (69,231 kills over 10 h 46 m, issue #631). No network, no locks, no model loads
  in there.
  **Every** worker's container healthcheck now runs `backend/scripts/celery_pool_healthcheck.py`
  (`inspect ping` is answered by MainProcess and cannot see a wedged pool). It reads
  `pool.implementation` and adapts: a threads pool passes on the reply alone, a prefork pool
  must also have children **and** must not show a fully-replaced pid set with a frozen
  accepted-task counter — that pair is the storm signature, and it is why "the child list is
  non-empty" was not enough (billiard appends a child to the pool *before* `start()`, so a
  pool killing children faster than they can signal UP always has pids to report).
  **Keep the probe cheap**: it runs every 30 s in every worker container. It talks to the
  broker in-process through a bare `Celery` client built by `app/core/broker_connection.py`
  and must not import `app.core.celery`, `app.core.config` or the `celery` CLI — the old
  `celery -A app.core.celery inspect` subprocess cost ~2.2 s CPU per probe against ~1.1 s now
  (`TestTheProbeStaysCheap` fails on any of those imports; a broker setting added to
  `core/celery.py` that the control exchange depends on belongs in `broker_connection.py`).
  ⚠️ Nothing in the compose set acts on `unhealthy`: there is no autoheal/watchtower container
  and `restart: always` fires only when the **main** process exits. The check makes the wedge
  visible; it does not recover from it.
- **`Timed out waiting for UP message` covers RESPAWNS ONLY — its absence proves nothing.**
  celery arms that kill timer from `on_process_up` via `hub.call_later`, so it exists only once
  the worker has a hub: the children forked when the pool is **first populated** predate it, and
  a hub blocked inside a long callback cannot fire it either. Anything slow on `worker_ready`
  runs in the MainProcess main thread and blocks exactly that loop — which is why
  `preload_models`' calls are bounded (`hf_hub_offline.load_with_timeout` for a Hub load),
  not just for tidiness. When a worker looks
  wedged with **no** such line in its logs, read `init_worker_process`'s `fork init
  started`/`fork init finished` pairs instead — those are emitted from the child and do not
  depend on the parent's loop.
- `request_id` is stamped on task headers at publish and cleared in `task_postrun`; never
  assume a ContextVar survives into the next task.
## Gotchas

- **`visibility_timeout` is set in `core/celery.py`'s `broker_transport_options`** —
  `CELERY_VISIBILITY_TIMEOUT` (default `21600`, 6h), not the Redis broker's 3600s default. This
  used to be unset, so `acks_late=True` transcription tasks (`core.py`, `preprocess.py`,
  `postprocess.py`) running past one hour were redelivered to another worker and transcribed
  twice — fixed, single source of truth is `core/celery.py`. Raising a file-length limit still
  needs this value to stay above the longest job it enables. It is NOT how a dead worker's
  stage comes back any more (the orphan reaper does that in minutes) — so never lower it to
  speed recovery up; it applies to every acks_late task, alive or not.
- **Model loading is per-worker and must not leak across queues.** `PRELOAD_GPU_MODELS=true`
  only on the GPU workers; `PRELOAD_REDACTION_MODELS=true` only on `celery-redaction`
  (dedicated CPU service owning the `redaction` queue, run under `nice`). Importing a
  model-loading module into a task that runs on the wrong queue wastes 15+ GB of VRAM.
- Redaction detection is **not** unconditional: `_dispatch_redaction` returns early unless
  `resolve_effective_config(db, user_id).enabled`, and redaction is opt-out by default.
  Enabling redaction later triggers lazy detection on first file open. (Both the
  `postprocess.py` comment and the `redaction_task.py` docstring claimed "always" until #296.)
- Multi-GPU: `--gpu-scale` runs **one engine per card** (`ENGINE_GPU_DEVICE_IDS`, default
  `ENGINE_GPU_DEVICE_ID`,`GPU_SCALE_DEVICE_ID`; `ot-engine`, then `ot-engine-b`/`-c`/`-d` of
  `deploy/compose/docker-compose.engine-scale.yml`). `celery-worker-gpu-scaled` only hands `gpu`-queue jobs to
  the engine `engine_client/dispatch.py` picks from the fleet registry (`--concurrency` =
  `GPU_SCALE_WORKERS`, default engines x `OT_ENGINE_MAX_INFLIGHT`); live sessions go to an engine
  with free slots (`services/live/engine_pick.py`); `system.update_gpu_stats` builds the
  admin panel's list from the fleet registry (each engine's record carries its card); the cpu
  worker holds no GPU reservation and runs no `nvidia-smi`. Nothing reads `GPU_SCALE_ENABLED`.

- **Flower's workers endpoint is a boot-time snapshot, not a live roster (issue #609).**
  `Flower.start()` issues exactly ONE `celery inspect` broadcast at process startup with a 1 s
  reply timeout and never re-inspects on a timer. A GPU worker that was still importing
  torch/whisperx, or running `@worker_ready preload_models()` synchronously in its own main
  thread (`PRELOAD_GPU_MODELS`, above), when Flower booted is absent from it
  **forever** — waiting and re-checking cannot help. **`--pool=threads` workers are NOT
  invisible to Celery** — an `inspect` broadcast reaches them fine, which is what their
  container healthchecks rely on; two prefork workers (`cpu-processor`, `cloud-asr`) lose the
  identical race, so the pool type is not the cause. Always read
  the workers endpoint with `?refresh=1` (Flower's own documented parameter, awaited server-side), never the
  unrefreshed endpoint — `scripts/test/gpu-scale-smoke.sh` and `scripts/dev/bulk-processing-cheatsheet.sh`
  both do this. `docker-compose.yml`'s flower `command:` also raises `--inspect_timeout` to 10 s
  so a refresh survives a GIL-bound worker.
