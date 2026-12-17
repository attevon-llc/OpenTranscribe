# Footprints: the measured table (FP-1)

- Plan: [05 Deployment footprints](../05-deployment-footprints.md), work item FP-1. Input of stop point S4.
- Written 2026-12-17 at commit `4bfd587b0`, read-only, before the phase-2 moves: every path is
  **today's** path (the base file is `docker-compose.yml` at the repo root). FP-2 resolves them
  through the move ledger.
- State: the four code questions are answered. The five measured questions have their script
  ([`footprints-measure.sh`](footprints-measure.sh)) and **no number yet**: no stack was started
  in this lane. Each such cell says `run: <id>` and names the row of the script's output that
  fills it. Nothing in this note is a measurement unless it cites a file and line.

Sources: Celery 5.7.0 (`backend/requirements.txt:71`): the workers guide (pool and concurrency
per worker, `-Q`, `--max-tasks-per-child`, and the remote control commands `cancel_consumer`,
`add_consumer`, `shutdown`, `ping` the script uses,
<https://docs.celeryq.dev/en/stable/userguide/workers.html>); the Compose merge rules
(<https://docs.docker.com/reference/compose-file/merge/>) and `deploy.replicas`
(<https://docs.docker.com/reference/compose-file/deploy/>). The pages are the ones plan 05
cites; they were not fetched again in this lane, so the script's four `celery control` lines
are checked by its first run, not by this note.

## The default this note proposes (S4)

1. **No `OT_FOOTPRINT` means `standard`**: today's layout, unchanged (C11). The installer's
   `auto` writes `tiny`, `small` or `standard` once.
2. **The home layout has four workers and beat, not three.** `celery-embedding-worker` is
   **not absorbed** (reason in "Embedding" below). `celery-nlp-worker` and `celery-redaction`
   go into `celery-cpu-worker`; `celery-cloud-asr-worker` goes into `celery-download-worker`.
   Redaction's absorption is confirmed by code and still has one measured condition (run
   `merged-c4`); if it fails, redaction also stays and the layout has five.
3. **`small`**: CPU worker 4 processes, I/O worker 8, search heap 2 GB, Flower and docs on.
4. **`tiny`**: CPU worker 2 processes, I/O worker 4, search heap 1 GB, Flower and docs off.
5. Whether `tiny` fits 8 GB with search on is **not known yet** (run `standard` and `heap-1g`).
   If it does not, that is the owner's choice named in the plan's "Stop and report if".

Container count: `standard` runs 9 Celery containers of which 8 start by default; the home
layout runs 5 (four workers and beat), and `tiny` also drops Flower and docs.

## Code questions

### 1. Pool and concurrency per queue

The 11 queues are `CeleryQueues.ALL` (`backend/app/core/queues.py:42-54`). Prefetch is 1 for
every worker (`worker_prefetch_multiplier`, `backend/app/core/celery.py:211`).

| Service | Command line | Queues | Pool | Concurrency | Work |
|---|---|---|---|---|---|
| `celery-worker` | `docker-compose.yml:591` | `gpu` | threads | 1 | Waits on the engine |
| `celery-download-worker` | `:662` | `download` | prefork | 5 | Waits on the network |
| `celery-cpu-worker` | `:730` | `cpu`, `utility`, `voiceprint-upgrade` | prefork | 8 | Mixed CPU and waiting |
| `celery-redaction` | `:814` | `redaction` | threads, under `nice -n 10` | 2 | Waits on the engine |
| `celery-cloud-asr-worker` | `:882` | `cloud-asr`, `engine` | prefork | 16 | Waits on a network stream |
| `celery-nlp-worker` | `:937` | `nlp`, `celery` | prefork | 4 | Waits on an LLM |
| `celery-embedding-worker` | `:994` | `embedding` | prefork | 1 | Waits on the engine and the search service |

- Pool-specific code: `init_worker_process` runs on `worker_process_init`, so only in prefork
  children (`backend/app/core/celery_worker_lifecycle.py:24,46`); `preload_models` runs on
  `worker_ready` in the main process of every worker (`:26,102`); recycling and the memory
  limit are prefork-only and the soft time limit is unreliable under threads
  (`backend/app/core/celery.py:214-217,231-233,440-487`).
- No worker loads a model (`celery_worker_lifecycle.py:111-112`).
- **The plan's home table holds, with one correction: embedding is not absorbed.**

What the home overlay must add, from a key-by-key comparison of the base services:

| Kept service | Absorbed | Environment the kept service lacks | Mounts it lacks | Secrets it lacks |
|---|---|---|---|---|
| `celery-cpu-worker` | `celery-nlp-worker` | none | none | none |
| `celery-cpu-worker` | `celery-redaction` | `PRELOAD_REDACTION_MODELS=true`, `REDACTION_PII_USE_GLINER` (`docker-compose.yml:829-830`) | none | none |
| `celery-download-worker` | `celery-cloud-asr-worker` | none | `pipeline_scratch:/scratch/opentranscribe` | none |

Three overlays set environment **only on a service the home layout turns off**, so their
settings would be lost without an error: `docker-compose.mock-llm.yml:32` and
`docker-compose.llm-test.yml:69` (`celery-nlp-worker`), `docker-compose.mock-asr.yml:40`
(`celery-cloud-asr-worker`). FP-2 adds them to the refused combinations (exit 2), beside
`--gpu-scale`, `DEMO_MODE=true` and the bench overlays. Every other overlay that touches an
absorbed service also touches its kept service with the same keys (`db-roles`, `embeddings`,
`engine-scale`, `lite`, `offline`, `prod`, `local`, the dev file).

### 2. Redaction in the prefork worker: absorb, on one measured condition

- The three tasks (`redaction.detect`, `redaction.reindex_all`,
  `redaction.render_masked_media`, `backend/app/core/celery_routing.py:165-167`) wait on the
  engine: detection is `Text.DetectPii` and `Text.Classify` (`docker-compose.yml:798-803`), the
  masked render is the engine's `MediaService.Redact`
  (`backend/app/services/redaction/masked_render.py:4-5,23-24`). Nothing in them needs threads.
- Prefork is the stricter pool: the time limits and child recycling that threads ignore start
  to work (`backend/app/core/celery.py:214,231-233`).
- `nice` is lost. It only lowered the priority of the waiting side; the model work is bounded
  by the engine's bulk admission class (`docker-compose.yml:800-803`).
- `PRELOAD_REDACTION_MODELS` in a shared worker: one call to `probe_detectors` in the main
  process at start; it loads nothing and a failure is logged as a warning
  (`celery_worker_lifecycle.py:113-124`). Open point for FP-2: `preload_models` requires every
  call to be bounded (`:104-109`) and `detector_probe.py` shows no timeout of its own; confirm
  the engine client's default bounds it before the flag is set on the CPU worker.
- Database pool: the absorbed queue takes the prefork pool, 2 connections and no overflow per
  process (`docker-compose.yml:775-776`), in place of the threads pool's 2 plus 3 (`:845-846`).
- **Condition (run `merged-c4`):** a backfill can fill every process of the shared worker, and
  priorities order tasks inside a queue, not across queues. Absorb if
  `cpu_task_wait_under_load_max` of `merged-c4` is under 5 s (the bound `queues.py:102` gives an
  interactive action) and no more than twice the `standard` value. Otherwise keep
  `celery-redaction`.

### 3. Embedding at more than one process: do not absorb

- The comment "concurrency=1 keeps one model loaded in memory" (`docker-compose.yml:991-993`)
  is stale: embeddings come from the engine (`SEARCH_EMBEDDING_PROVIDER = "remote"`,
  `backend/app/core/settings_search.py:228`; `backend/app/engine_client/embed.py:107`).
- What concurrency 1 protects **today** is different and real. The queue carries
  `index_transcript_search`, `search.chunk_rebuild_batch` and `search.tenant_move_batch`
  (`celery_routing.py:94,101,169`). Two overlapping index writes for one file are "not
  serialised by anything" and leave stale chunks (`backend/app/services/search/indexing/chunk_plane.py:185-190`),
  and the recovery sweep sends a second dispatch for a file whose indexing is in flight "by
  design" (`:171-173`). One process on this queue is the only thing that makes those writes run
  one after another.
- A merged worker has one concurrency for all its queues, so absorbing means more than one
  process. **Keep `celery-embedding-worker` as it is** (the plan's fallback: four workers).
- It becomes absorbable when a per-file lock serialises the writers (finding 3 below). Cost of
  keeping it: one idle worker of two processes, `run: standard`, row `celery-embedding-worker`.

### 4. Database connections

Arithmetic of `backend/tests/unit/test_db_connection_budget.py:91-120` (pool plus overflow,
times processes; prefork counts concurrency plus the main process), run on the base file:

| Service | Per process | Processes | Standard | Home `small` | Home `tiny` |
|---|---|---|---|---|---|
| `backend` | 33 | 2 | 66 | 66 | 66 |
| `celery-worker` | 5 | 1 | 5 | 5 | 5 |
| `celery-cpu-worker` | 2 | concurrency + 1 | 18 | 10 | 6 |
| `celery-download-worker` | 2 | concurrency + 1 | 12 | 18 | 10 |
| `celery-redaction` | 5 | 1 | 5 | 0 | 0 |
| `celery-cloud-asr-worker` | 2 | 17 | 34 | 0 | 0 |
| `celery-nlp-worker` | 2 | 5 | 10 | 0 | 0 |
| `celery-embedding-worker` | 2 | 2 | 4 | 4 | 4 |
| `celery-beat` | 2 | 1 | 2 | 2 | 2 |
| `internal-rpc` | 4 | 1 | 4 | 4 | 4 |
| **Total** | | | **160** | **109** | **97** |

Usable: 197 (`max_connections` 200, `docker-compose.yml:29`, minus 3 reserved, test `:41-42`).
**The home overlay sets no pool variable.** FP-2 extends `_WORKER_OVERLAYS` (test `:124`) with
the home overlay so the test counts the merged commands.

## Measured questions: what the script writes

Run once by the coordinator on a throwaway stack, with a real speech clip:

```bash
docs/design/repo-hardening/inventory/footprints-measure.sh --project otfresh-<name> --clip <file> \
  --phases "standard merged optional heap" \
  --heap-restart-cmd './opentr.sh start dev --fresh <name> --port-offset <N>'
```

It writes `services.tsv` (`run`, `service`, `container`, `idle_bytes`, `peak_bytes`,
`cgroup_peak_bytes`, `samples`) and `runs.tsv` (`run`, `metric`, `value`, `unit`).

| Question | Run id | Rows that answer it | Decides |
|---|---|---|---|
| Memory per container | `standard` | every service: `idle_bytes`, `peak_bytes` | `min_ram_gb` |
| Merged concurrency | `merged-c2`, `merged-c4`, `merged-c<cores>` | `merged_worker_pss_after_job`; `celery-cpu-worker` `peak_bytes` | `cpu_worker_concurrency` |
| Redaction in the shared worker | `standard`, `merged-c4` | `cpu_task_wait_under_load_max` | absorb or keep (question 2) |
| Search on `tiny` | `heap-512m`, `heap-1g`, `heap-2g` | `verdict`, `search_oom_killed`; `opensearch` `peak_bytes` | `search_heap` |
| Flower and docs at zero | `optional` | `http_status/`, `http_status/flower/`, `http_status/docs/`, `frontend_state` | the `flower` and `docs` columns |
| CPU-only transcription | `standard`, on a stack started CPU-only | `upload_to_completed`, `engine_profiles` | the time bound of the `tiny` scenario |

Limits the coordinator should know:

- The merged run starts one extra worker inside the CPU worker's container and takes the queues
  off the stock one, so the home overlay is not needed to measure it. The container's
  `peak_bytes` therefore includes the idle stock worker; `merged_worker_pss_after_job` does not.
- The heap phase recreates the search container through the launcher line it is given and stops
  with exit 2 if the container did not get the heap.
- A dev stack's frontend is Vite, so `optional` records `skipped` there. It needs a stack built
  with the nginx frontend. What code already shows: the frontend's nginx resolves `flower` and
  `docs` per request and answers 502 on those paths only (`frontend/nginx.conf:55-64,111,282`);
  Flower at zero replicas under the nginx overlay is a shipped chain (`docker-compose.demo.yml:68-70`,
  `docker-compose.demo-cloudflare.yml:3-4`) although that overlay waits for both services
  (`docker-compose.nginx.yml:58-63`); docs at zero has no shipped chain yet.
- CPU path, by code: with no GPU overlay the engine's GPU profile is `cpu`
  (`docker-compose.yml:1276`; `auto` under `docker-compose.engine-gpu.yml:27`), which runs
  `whisper-large-v3-turbo` on the CPU with no VRAM budget
  (`engine/config/profiles/cpu.toml:12-16,56-64`). The installer's `--cpu` is
  `setup-opentranscribe.sh:2668`; `TEST_USE_GPU` is `scripts/release-tests/test-fresh-install.sh:68`.

## The home table (final for FP-2, pending the two marked cells)

| Service kept | Queues | Pool | Concurrency | Absorbs (`deploy.replicas: 0`) |
|---|---|---|---|---|
| `celery-worker` | `gpu` | threads | 1 (`docker-compose.yml:591`) | none |
| `celery-cpu-worker` | `cpu`, `utility`, `voiceprint-upgrade`, `nlp`, `celery`, `redaction` | prefork | `OT_HOME_CPU_CONCURRENCY` | `celery-nlp-worker`; `celery-redaction` if run `merged-c4` passes |
| `celery-download-worker` | `download`, `cloud-asr`, `engine` | prefork | `OT_HOME_IO_CONCURRENCY` | `celery-cloud-asr-worker` |
| `celery-embedding-worker` | `embedding` | prefork | 1 (`docker-compose.yml:994`) | none, unchanged |
| `celery-beat` | none | | 1 (`docker-compose.yml:1050`) | none |

The kept services keep their `--hostname` (`cpu-processor@%h`, `media-downloader@%h`), which
their health checks name.

## Rows for `deploy/footprints.tsv`

| Column | `tiny` | `small` | `standard` | Evidence |
|---|---|---|---|---|
| `layout` | `home` | `home` | `split` | Plan 05, Design |
| `cpu_worker_concurrency` | 2, proposed | 4, proposed | 8 | `standard`: `docker-compose.yml:730`. Others: `run: merged-c2`, `merged-c4` |
| `io_worker_concurrency` | 4, proposed | 8, proposed | 5 and 16 (two workers) | `standard`: `docker-compose.yml:662,882`. Others: `run: standard`, the two I/O workers' `idle_bytes` per process |
| `search_heap` | `1g`, proposed | `2g`, proposed | `4g` | `docker-compose.yml:306-310`; `run: heap-1g`, `heap-2g` (`heap-512m` may lower `tiny`) |
| `engine_gpu_profile` | empty | empty | empty | Empty keeps the chain's own default: `cpu` or `auto` (`docker-compose.yml:1276`, `docker-compose.engine-gpu.yml:27`) |
| `engine_cpu_profile` | empty | empty | empty | Empty keeps `server` (`docker-compose.yml:1282`) |
| `flower` | 0 | 1 | 1 | `run: optional` |
| `docs` | 0 | 1 | 1 | `run: optional` |
| `min_ram_gb` | `run: standard` + `heap-1g` | `run: standard` + `heap-2g` | `run: standard` | Sum of `peak_bytes` of the services the footprint runs, with the heap run's search row, plus 2 GB for the host, rounded up |
| `min_vram_gb` | 0 | 12 | 12 | `engine/config/profiles/cpu.toml:14`; the smallest measured GPU profile is `rtx3080ti-12g.toml:1-5` |

"Proposed" marks a value chosen from the code and not yet confirmed by its run. The overlay's
written defaults equal the `small` row: `${OT_HOME_CPU_CONCURRENCY:-4}`,
`${OT_HOME_IO_CONCURRENCY:-8}`.

## Findings outside this lane's paths

| # | Path | Evidence | Fix |
|---|---|---|---|
| 1 | `docker-compose.yml:991-993` | The comment says the embedding worker keeps a model loaded; no worker loads one (`celery_worker_lifecycle.py:111-112`) | Rewrite it: one process serialises index writes per file |
| 2 | `docker-compose.prod.yml:114-116` | Mounts the Hugging Face cache into the embedding worker for a CPU cross-encoder; reranking runs in the engine (`backend/app/services/chat/reranker_probe.py:3-5`) | Remove the mount, or name what still reads it |
| 3 | `backend/app/services/search/indexing/chunk_plane.py:185-190` | Overlapping index writes of one file are serialised only by the embedding worker's concurrency of 1; a second replica of that worker breaks it | A per-file lock around the write, with a failing test first; then embedding can be absorbed |
| 4 | `docker-compose.mock-llm.yml:32`, `docker-compose.llm-test.yml:69`, `docker-compose.mock-asr.yml:40` | Environment only on a service the home layout turns off | FP-2: refuse these with the home layout (exit 2) |
