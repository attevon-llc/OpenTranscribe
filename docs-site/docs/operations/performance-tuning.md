---
title: Performance Tuning
description: Optimize transcription speed, GPU utilization, and system performance
---

Tuning for throughput on your hardware. To size a deployment for a number of concurrent people (database connections, API workers, memory), see [Scaling and Sizing](scaling-and-sizing.md).

## Transcription Performance

### What the engine decides for you

The Rust engine owns batching, precision and device placement; there are no `BATCH_SIZE`, `COMPUTE_TYPE`, `TORCH_DEVICE` or `WHISPER_COMPUTE_TYPE` settings. The engine reads the card it opens, picks a GPU profile from its name and memory (`gpu.profile = "auto"`), and the profile and `engine/config/defaults.toml` set the VRAM budget, the Whisper lane size and the batch classes. See [Engine](./engine-preview.md#configuration-and-the-pending-values) to read or change them (`./opentr.sh engine config print --effective`).

What you can still choose:

| Lever | Where | Effect |
|---|---|---|
| Model | Settings, Transcription, else `WHISPER_MODEL` (the size chosen is the one that runs; see [Whisper models](../features/whisper-models.md#which-model-stays-loaded)) | `large-v3-turbo` (default) is much faster than `large-v3`; Parakeet (the opt-in setting **Auto**, a second model on the card) is faster still for the languages it covers |
| Beam size | `WHISPER_BEAM_SIZE` (default 5) | `1` is greedy decoding: faster, slightly less accurate |
| Jobs in parallel | `--gpu-scale`, `ENGINE_GPU_DEVICE_IDS`, `GPU_SCALE_WORKERS`, `OT_ENGINE_MAX_INFLIGHT` | One engine per listed card, and more jobs in flight on each |
| VRAM budget and lane size | engine profile or operator file (`OT_ENGINE__GPU__VRAM_BUDGET_MB`, `models.whisper-large-v3-turbo.native.lane.groups`) | Smaller values fit smaller cards at lower speed |
| Reserved memory | `ENGINE_RESERVED_EXTERNAL_MB` | Keeps VRAM free for a neighbour that bursts faster than the engine samples |

**Low-VRAM cards.** There is no hybrid mode. On a 12 GB card the engine was measured with the budget lowered: 8 GB runs at full speed, about 6.6 GB runs with a lane of 4 groups (10 to 20 percent slower for one job), about 6.2 GB with 2 groups (about 1.5 to 1.7 times slower for one job), both slower again when jobs share the lane, and 6 GB or less refuses Whisper with the reason (speaker detection alone fits in about 4 GB). The figures and their conditions are in [Hardware requirements](../installation/hardware-requirements.md#recommended-configuration).

**On the CPU** (no card, or the `cpu` profile) the engine runs the same Whisper graph on its own threads, with decoder weights packed once at model load (some extra RAM) and the voice-activity model on the shared CPU pool; results are bit-identical to the unpacked path on x86-64 with FMA. `cpu.profile` (`OT_ENGINE__CPU__PROFILE`) is `server` (every core, the default) or `desktop` (half of them at a lower priority).

**INT8 weights** are chosen per Whisper model in **Settings → Transcription & Speakers → Transcription → Model library** ([Model precision](../features/model-precision.md)); for the main slot the operator switch is `models.whisper-large-v3-turbo.native.weights`: `"f16"` (default) or `"i8"` (INT8 encoder linear layers, cards only; with `"i8"` set, `./scripts/ops/download-models.sh` also writes the export). It stays `f16`: measured on 2026-12-08 (RTX 3080 Ti, AMI dev, 9.67 h) INT8 raised pooled word error rate by 0.18 points (27.84 % to 28.03 %; 13 of 18 files worse), ran 12 % faster (224x to 252x real time) and used about 450 MiB less VRAM peak. That is over the +0.1 point bound for switching the default, and a repeat run matched to six digits. INT8 stays an opt-in for cards short of memory.

**Transcription VRAM is constant per batch**; it does not scale with audio duration. Longer files process more windows at the same peak.

### Model Selection Impact

`large-v3-turbo` (default) is much faster than `large-v3` with excellent English accuracy; use `large-v3` for translation to English or the best non-English accuracy, and Parakeet TDT 0.6B v3 (25 European languages, no translation) for the most speed. The model list and routing are in [Local transcription models](../features/local-transcription-models.md); the model is chosen in the admin UI.

## GPU Optimization

### Memory on the card

The engine leases VRAM to each model from one budget (Whisper, Parakeet, speaker detection, alignment, embeddings, the text models), evicts idle models (background work first, live sessions last) when another needs room, and gives memory back when another process on the card exits. A job that cannot fit is refused before it decodes, with the figures in the log. Playback transcodes on the card's hardware encoder lease their own small amounts through the same governor. Live sessions have a small reserve of that budget batch work cannot take, and batch work gives way when a session needs more ([Live capacity](./live-capacity.md#live-sessions-beside-batch-jobs)).

### Concurrent Processing

How many files the engine processes at once is its admission (`OT_ENGINE_MAX_INFLIGHT`, default 2) and VRAM budget. The Celery `gpu` worker threads only wait for engine jobs:

```bash
# In .env
GPU_WORKER_POOL=threads
GPU_CONCURRENT_REQUESTS=1  # engine jobs one gpu worker keeps in flight
```

**Multi-GPU scaling** runs one engine per listed card:

```bash
# The --gpu-scale flag is what enables scaling (GPU_SCALE_ENABLED does not)
ENGINE_GPU_DEVICE_IDS=1,2   # One engine per card, up to four
#GPU_SCALE_WORKERS=4        # Jobs handed to the engines at once (unset: engines x OT_ENGINE_MAX_INFLIGHT)
./opentr.sh start dev --gpu-scale
```

See the [Multi-GPU Scaling](../configuration/multi-gpu-scaling) documentation for details.

### Fair sharing between users

Transcriptions are queued by priority, first come first served within a priority. Without a
limit, one user who uploads a folder of 500 files would put every other user's file behind all
500. So a user's first 5 queued or running transcriptions go in at the normal priority, and each
one after that goes in one step lower: another user's new file starts as soon as those first 5
are through, ahead of the rest of the bulk upload. The bulk owner's own files still run in the
order they were uploaded.

An administrator sets the limit in **Settings > File status > Recovery > Fair sharing between
users** (default `5`; `0` turns the rule off and restores strict first-come order). The value is
stored in the database (`transcription.fair_share_threshold`), applies within 30 seconds, and
needs no restart.

A run's priority is decided when it is queued, so lowering the limit does not reorder runs
already waiting, and an automatic retry of an interrupted run always keeps its place at the front.

## PostgreSQL Tuning

OpenTranscribe configures PostgreSQL with tuning parameters optimized for transcription workloads (2500+ files, 1M+ segments on SSD storage). All values are configurable via `.env`.

| Parameter | Default | Purpose | When to Increase |
|-----------|---------|---------|------------------|
| `PG_SHARED_BUFFERS` | 256 MB | Shared memory for caching | Set to 25% of available RAM (e.g., 2 GB for 8 GB RAM) |
| `PG_EFFECTIVE_CACHE_SIZE` | 1 GB | Planner's estimate of OS cache | Set to 50-75% of available RAM |
| `PG_WORK_MEM` | 16 MB | Per-operation sort/hash memory | Increase for complex queries; careful -- multiplied by connections |
| `PG_MAINTENANCE_WORK_MEM` | 128 MB | VACUUM, CREATE INDEX operations | Increase to 256-512 MB for faster index rebuilds |
| `PG_RANDOM_PAGE_COST` | 1.1 | Planner cost estimate for random I/O | Already tuned for SSD; use 4.0 for spinning disks |
| `PG_EFFECTIVE_IO_CONCURRENCY` | 200 | Concurrent I/O operations | Already tuned for SSD; use 2 for spinning disks |
| `PG_MAX_CONNECTIONS` | 200 | Maximum client connections | Increase if connection errors appear |

### Connection budget

Every pool belongs to one process, and the worst case across the API and every worker must stay below
`PG_MAX_CONNECTIONS` minus 3 reserved slots. If you raise a worker's concurrency (for example
`CLOUD_ASR_CONCURRENCY`), a pool, or `UVICORN_WORKERS`, raise `PG_MAX_CONNECTIONS` with it. The
formula, the sizing table, API workers versus replicas, and probe settings are in
[Scaling and sizing](./scaling-and-sizing.md#3-size-the-database-connection-budget).

`wal_buffers` (16 MB), `checkpoint_completion_target` (0.9) and `default_statistics_target` (100) are fixed in `docker-compose.yml`.

### Recommended Configurations by System RAM

| System RAM | shared_buffers | effective_cache_size | work_mem | maintenance_work_mem |
|-----------|---------------|---------------------|----------|---------------------|
| 4 GB | 256 MB (default) | 1 GB (default) | 16 MB | 128 MB |
| 8 GB | 2 GB | 6 GB | 32 MB | 256 MB |
| 16 GB | 4 GB | 12 GB | 64 MB | 512 MB |
| 32 GB+ | 8 GB | 24 GB | 128 MB | 1 GB |

Monitor cache hit ratio -- it should be above 95%:

```bash
docker compose $(./opentranscribe.sh compose-files 2>/dev/null) exec postgres psql -U postgres -d opentranscribe -c \
  "SELECT round(100.0 * sum(blks_hit) / nullif(sum(blks_hit + blks_read), 0), 2) AS cache_hit_ratio
   FROM pg_stat_database WHERE datname = 'opentranscribe';"
```

OpenSearch Heap: What It Is Actually For, OpenSearch Tuning: see [Size and tune OpenSearch](./opensearch-tuning.md).

## Redis Optimization

Redis is the Celery broker and result backend and usually stays under 100 MB (`docker exec opentranscribe-redis redis-cli info memory`: watch `used_memory_human`, `maxmemory_human`, `evicted_keys`). Defaults: `maxmemory` unlimited (set 256 MB to 1 GB if you want a cap), `maxmemory-policy` `noeviction` (`allkeys-lru` if memory-constrained), RDB snapshots (fine; disable AOF for speed), and set `REDIS_PASSWORD` for production.

LLM Throughput: see [Run a self-hosted LLM server](./self-hosted-llm.md).

## Celery Worker Tuning

Worker Configuration: see [Workers and queues](../configuration/workers-and-queues.md).

### Tuning Concurrency

```bash
# In .env
GPU_CONCURRENT_REQUESTS=1   # GPU worker concurrency (default: 1)
DOWNLOAD_CONCURRENCY=5      # Download worker concurrency (default 5)
NLP_CONCURRENCY=4           # NLP/LLM worker concurrency
CPU_WORKER_CONCURRENCY=8    # CPU worker concurrency
REDACTION_CONCURRENCY=2     # Redaction worker concurrency
CLOUD_ASR_CONCURRENCY=16    # Cloud ASR worker concurrency
```

**GPU worker concurrency** only sets how many engine jobs one `gpu` worker keeps waiting on; the engine's admission and VRAM budget bound the real parallelism, so leave it at 1.

**NLP worker concurrency** can be increased if your LLM provider handles concurrent requests well. With self-hosted vLLM, match this to `--max-num-seqs` on the LLM server.

### Prefetch Multiplier

Celery prefetches tasks by default, which causes uneven distribution for long-running GPU tasks. OpenTranscribe already sets `worker_prefetch_multiplier=1` in `backend/app/core/celery.py` for every worker; there is nothing to configure.

## Network & I/O

### Object store performance

The bundled object store (Silo, the `minio` service) holds all media. For large batch imports use SSD storage on a fast filesystem (ext4 or XFS); for NAS/NFS mount with `noatime,async`. The defaults suit most deployments.

### Model Cache Location

The engine's models (several GB) are cached on disk and loaded to the card on first use. Place the cache on fast storage:

```bash
# In .env
MODEL_CACHE_DIR=/path/to/fast/ssd/models
```

For NFS/NAS model storage: the initial model load will be slower (~30s vs ~5s on local SSD). This only affects cold starts and engine restarts; a loaded model stays resident until the governor evicts it.

## Scaling Decision Matrix

Engine figures: [Hardware requirements](../installation/hardware-requirements.md#recommended-configuration); the two pipelines on one card: [Engine kernels](../developer-guide/engine-kernels.md#what-the-kernels-bought-measured).

| Symptom | Root Cause | Solution | Cost |
|---------|-----------|----------|------|
| `gpu` queue backing up, GPU utilization 100% | GPU is the bottleneck | Add a second engine on another GPU or raise `GPU_SCALE_WORKERS` within the engine's admission | Hardware cost |
| `gpu` queue backing up, GPU utilization under 50% | I/O or CPU bottleneck | Move model cache to SSD, increase CPU workers | Low |
| Jobs refused or slow on a shared card | Another process holds the card's VRAM | Free the card or move the other program (`nvidia-smi`) | Hardware cost |
| LLM tasks slow | vLLM concurrent request limit | Increase `--max-num-seqs` | Free (config change) |
| LLM tasks slow, vLLM GPU at 100% | LLM GPU is the bottleneck | Add dedicated LLM GPU or use cloud API | Hardware/API cost |
| Database queries slow | PostgreSQL needs tuning | Increase `shared_buffers`, `work_mem` | Free (config change) |
| Search queries slow | CPU or disk on the OpenSearch host (heap is sized for the embedding model, not for data volume; see above) | Check CPU and disk first; raise `OPENSEARCH_JAVA_OPTS` only if the model needs it | CPU/RAM |
| Many concurrent users, API slow | Backend needs scaling | On an orchestrator, more API replicas with a migrate Job (see below); otherwise scale Celery workers (`REDACTION_CONCURRENCY`, `--gpu-scale`) | CPU/RAM |
| Download queue backing up | Network bandwidth | Increase `DOWNLOAD_CONCURRENCY`, check bandwidth | Free/network |

### Running more than one `backend` replica

The shipped compose files run **one** backend (a fixed `container_name`). On an orchestrator you can run more if:

1. **Migrations run once, before the rollout**, as a Job running `python -m app.startup.migrate`, and every API replica sets `RUN_MIGRATIONS_ON_STARTUP=false`; a replica that starts early answers 503 on `/health/ready` until the schema is at head ([How migrations run](./upgrading.md#how-migrations-run)).
2. **All replicas share one Redis.** The startup steps on shared state (`search_index_maintenance`, index repair, recovery and backfill dispatches, media-bucket setup) are elected through Redis, so one replica per rollout runs each.
3. **Engine models are provisioned once** into a shared `ENGINE_MODELS_DIR` with `./scripts/ops/download-models.sh`; check each engine with `./opentr.sh engine healthcheck --ready`.

Multi-replica operation is not in the release test matrix. Scaling the workers (`REDACTION_CONCURRENCY`, more Celery worker replicas, `--gpu-scale`) is still the first lever.

### When to Scale Vertically vs. Horizontally

Scale vertically for VRAM (8 to 24 GB removes constraints for most files), RAM (PostgreSQL and OpenSearch caching) and NVMe (model loading, media I/O). Scale horizontally with more engines on separate GPUs, more CPU workers, and separate machines for LLM inference. Use cloud APIs when GPU cost exceeds API cost or the load is bursty; configure a provider under **Settings > LLM Provider Configuration**.
