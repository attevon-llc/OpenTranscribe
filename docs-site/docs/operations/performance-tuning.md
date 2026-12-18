---
title: Performance Tuning
description: Optimize transcription speed, GPU utilization, and system performance
---

This guide covers tuning OpenTranscribe for maximum throughput on your hardware. The transcription pipeline, GPU utilization, database, search, and task queue settings all contribute to overall performance. To size a deployment for a number of concurrent people (database connections, API workers, memory), see [Scaling and Sizing](scaling-and-sizing.md).

## Transcription Performance

### What the engine decides for you

In v0.7.0 the Rust engine owns batching, precision and device placement. There are no `BATCH_SIZE`, `COMPUTE_TYPE`, `TORCH_DEVICE` or `WHISPER_COMPUTE_TYPE` settings any more (they were read by the removed Python paths). The engine reads the card it opens, picks a GPU profile from its name and memory (`gpu.profile = "auto"`), and the profile and `engine/config/defaults.toml` set the VRAM budget, the Whisper lane size and the batch classes. See [Engine](./engine-preview.md#configuration-and-the-pending-values) to read or change them (`./opentr.sh engine config print --effective`).

What you can still choose:

| Lever | Where | Effect |
|---|---|---|
| Model | `WHISPER_MODEL` or Settings, Transcription | `large-v3-turbo` (default) is much faster than `large-v3`; Parakeet (setting **Auto**) is faster still for the languages it covers |
| Beam size | `WHISPER_BEAM_SIZE` (default 5) | `1` is greedy decoding: faster, slightly less accurate |
| Jobs in parallel | `--gpu-scale`, `ENGINE_GPU_DEVICE_IDS`, `GPU_SCALE_WORKERS`, `OT_ENGINE_MAX_INFLIGHT` | One engine per listed card, and more jobs in flight on each |
| VRAM budget and lane size | engine profile or operator file (`OT_ENGINE__GPU__VRAM_BUDGET_MB`, `models.whisper-large-v3-turbo.native.lane.groups`) | Smaller values fit smaller cards at lower speed |
| Reserved memory | `ENGINE_RESERVED_EXTERNAL_MB` | Keeps VRAM free for a neighbour that bursts faster than the engine samples |

```bash
WHISPER_BEAM_SIZE=1   # fastest, slightly less accurate
```

**Low-VRAM cards.** There is no hybrid mode. On a 12 GB card the engine was measured with the budget lowered: 8 GB runs at full speed, about 6.6 GB runs with a lane of 4 groups (10 to 20 percent slower for one job), about 6.2 GB with 2 groups (about 1.5 to 1.7 times slower for one job), both slower again when jobs share the lane, and 6 GB or less refuses Whisper with the reason (speaker detection alone fits in about 4 GB). The figures and their conditions are in [Hardware requirements](../installation/hardware-requirements.md#recommended-configuration).

**On the CPU** (a host without a card, or the `cpu` profile) the engine runs the same Whisper model graph on its own CPU threads. Two things keep that path fast, with no setting: the decoder's weights are packed once when the model loads, so each decoding step reads them in the layout the matrix kernel wants instead of repacking them on every call (this costs some extra RAM for the packed copy), and the voice-activity model runs on the engine's shared CPU pool rather than a single thread. Both give bit-identical results to the unpacked path on x86-64 with FMA (other CPU kernels are not yet checked). How much of the machine the engine takes is `cpu.profile`: `server` (the default) uses every core, `desktop` half of them at a lower priority (`OT_ENGINE__CPU__PROFILE=desktop`).

**INT8 weights** are chosen per installed Whisper model in **Settings → Transcription & Speakers → Model library** (see [Model precision](../features/model-precision.md)); for the main slot the operator switch is `models.whisper-large-v3-turbo.native.weights`: `"f16"` (the default) or `"i8"`, which serves an export whose encoder linear layers are INT8 (on a card only; the CPU path computes in FP32 from the FP16 export). It stays `f16`: INT8 was measured against FP16 on 2026-12-08 (RTX 3080 Ti, AMI dev, 18 meetings, 9.67 h, 94,430 reference words, speaker detection off, one engine job at a time) and gives up accuracy for its speed. With `"i8"` set, `./scripts/ops/download-models.sh` also writes the INT8 export.

| Whisper large-v3-turbo, AMI dev | FP16 (default) | INT8 | INT8 minus FP16 |
|---|---|---|---|
| Word error rate | 27.84 % | 28.03 % | +0.18 points (13 of 18 files worse, worst +0.64) |
| Speed, whole job | 224x real time | 252x real time | +12 % |
| Engine process VRAM peak | 4612 MiB | 4164 MiB | about -450 MiB |
| Word start, median error | 60 ms | 60 ms | 0 ms |

The accuracy bound for switching the default was +0.1 points of pooled word error rate and of the worst file; INT8 is over it on both, and a repeat run gave the same figures to six digits, so the difference is not noise. INT8 stays an opt-in for cards short of memory.

**Transcription VRAM is constant per batch**; it does not scale with audio duration. Longer files process more windows at the same peak.

### Model Selection Impact

| Model | Speed | English | Multilingual | Translation |
|-------|-------|---------|--------------|-------------|
| `large-v3-turbo` (default) | Much faster | Excellent | Good | **No** |
| `large-v3` | Slow | Excellent | Best | Yes |
| `large-v2` | Slow | Excellent | Good | Yes |
| Parakeet TDT 0.6B v3 | Fastest | Excellent | 25 European languages | **No** |

Use `large-v3-turbo` unless you need translation to English or maximum non-English accuracy. The model list and the Whisper-or-Parakeet routing are in [Local transcription models](../features/local-transcription-models.md).

```bash
WHISPER_MODEL=large-v3-turbo
```

The local model can also be chosen in the admin UI, which takes precedence over the environment variable.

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

Additional hardcoded tuning (in `docker-compose.yml`):

| Parameter | Value | Purpose |
|-----------|-------|---------|
| `wal_buffers` | 16 MB | Write-ahead log buffer size |
| `checkpoint_completion_target` | 0.9 | Spread checkpoint I/O over time |
| `default_statistics_target` | 100 | Statistics sampling for query planner |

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

## OpenSearch Heap: What It Is Actually For

**Heap is sized for the embedding model, not for your data.** This surprises people, and
the numbers below are measured on a real cluster (2026-08-18, `opensearch:3.4.0`) rather
than reasoned from documentation — an earlier version of this guidance was wrong on every
figure.

That applies to the legacy `opensearch` embedding provider. With the default (`SEARCH_EMBEDDING_PROVIDER=remote`, the engine computes the vectors) OpenSearch loads no model, so the model rows below do not apply; the heap figures for that case have not been re-measured.

Measured on a working install: **25 indices, 52,053 documents, 188 MB on disk**, and
Lucene segment memory **0.0 MB** (modern Lucene keeps it off-heap). Your transcripts are
not what consumes heap.

### The default is a locked cost

```yaml
OPENSEARCH_JAVA_OPTS=-Xms4g -Xmx4g   # docker-compose.yml default
bootstrap.memory_lock=true
```

`Xms == Xmx` means the full 4 GB is claimed **at startup**, and `memory_lock` **pins it in
RAM** where it cannot be swapped or reclaimed. On a 16 GB laptop that is 4 GB gone before
Postgres, MinIO, Redis, the backend and the ASR models get anything.

### Verified smaller profiles

Each row was tested end to end — register the model, deploy it, and run a **real
prediction**:

| Heap | What it runs | Verified |
|---|---|---|
| **1 GB** | the default model (`all-MiniLM-L6-v2`, 87.5 MB) | ✅ returns 384-dim vectors |
| **2 GB** | every English model, incl. `all-mpnet-base-v2` (418.7 MB) | ✅ returns 768-dim vectors |
| **4 GB** | default; headroom for indexing bursts and multilingual models | ✅ |

```bash
# in .env — for a laptop or a small VM
OPENSEARCH_JAVA_OPTS=-Xms2g -Xmx2g
```

Keep `Xms` equal to `Xmx`. A differing pair makes the JVM resize the heap at runtime
(pause spikes), and `bootstrap.memory_lock` expects a fixed heap.

### ⚠️ "Deployed" does not mean "working"

`all-mpnet-base-v2` on a 1 GB heap reports `DEPLOY: COMPLETED` and then **fails to produce
an embedding**. Any health check that reads model *state* calls that cluster healthy. If
you shrink the heap, verify with a real prediction:

```bash
python3 scripts/guards/verify-embedding-models.py --url http://localhost:9200
```

### ⚠️ A high heap percentage is usually NOT a problem

Java frees memory when it feels pressure, not when it finishes with it. A cluster sitting
at 83–89% heap with **0 full GCs in 25 hours** and young-generation GCs averaging 12.6 ms
is healthy — that number is mostly uncollected garbage, not live data. See
[Monitoring](./monitoring.md) for how to tell a real breaker trip from a false one before
adding heap that will not help.

## OpenSearch Tuning

### Refresh Interval

By default, OpenSearch refreshes indices every 1 second. During bulk operations (reindexing, batch imports), increase the refresh interval:

```bash
# Set refresh interval to 30 seconds during bulk operations
curl -X PUT http://localhost:5180/transcript_chunks/_settings \
  -H 'Content-Type: application/json' \
  -d '{"index": {"refresh_interval": "30s"}}'

# Reset to default after bulk operation
curl -X PUT http://localhost:5180/transcript_chunks/_settings \
  -H 'Content-Type: application/json' \
  -d '{"index": {"refresh_interval": "1s"}}'
```

### Neural Search Model

The engine computes search embeddings by default (`all-MiniLM-L6-v2`, 384 dimensions), so OpenSearch runs no model; see [Neural Search Setup](../configuration/neural-search-setup.md). Only the legacy `opensearch` provider runs a sentence-transformer inside the OpenSearch JVM, on its CPU.

Key ML Commons settings for that provider (already configured in `docker-compose.yml`):

| Setting | Value | Purpose |
|---------|-------|---------|
| `plugins.ml_commons.only_run_on_ml_node` | false | Run ML on data nodes (single-node) |
| `plugins.ml_commons.native_memory_threshold` | 99 | Allow high native memory for models |
| `plugins.ml_commons.model_access_control_enabled` | false | Simplified access for single-node |

## Redis Optimization

Redis serves as the Celery broker and result backend.

### Memory Configuration

```bash
# Check current memory usage
docker exec opentranscribe-redis redis-cli info memory

# Key metrics to watch:
# used_memory_human - current usage
# maxmemory_human - configured limit (0 = unlimited)
# evicted_keys - keys removed due to memory pressure
```

### Recommendations

| Setting | Default | Recommendation |
|---------|---------|---------------|
| `maxmemory` | Unlimited | Set to 256 MB - 1 GB depending on workload |
| `maxmemory-policy` | `noeviction` | Use `allkeys-lru` if memory-constrained |
| Persistence | RDB snapshots | Default is fine; disable AOF for performance |
| Password | None | Set `REDIS_PASSWORD` in `.env` for production |

For most deployments, Redis memory usage stays under 100 MB. It primarily stores Celery task metadata and results, not large data.

## LLM Throughput

Summaries, chat answers and speaker identification all wait on the LLM, so their speed is set by a
chain of limits: the **innermost one binds**. Raising an outer limit does nothing while an inner one
is lower, so size the chain together. In order from the request outward:

```text
requests the caller sends at once  <  app concurrency limits  <  vLLM --max-num-seqs
```

### vLLM side

The test overlay (`deploy/compose/dev/docker-compose.llm-test.yml`) starts vLLM with these flags; the same flags apply
to any vLLM you point OpenTranscribe at.

| Flag | Overlay default | Notes |
|------|-----------------|-------|
| `--max-num-seqs` | 16 (`LLM_TEST_VLLM_MAX_SEQS`) | Sequences decoded together. The hard ceiling on parallel requests; anything above it queues. |
| `--max-num-batched-tokens` | 20000 (`LLM_TEST_VLLM_BATCHED_TOKENS`) | Do not raise it expecting more throughput. Measured on this host, 32768 was **worse**: the KV cache shrank and "Maximum concurrency" fell from 16.45x to 12.03x. |
| `--limit-mm-per-prompt` | `{"image":0,"audio":0,"video":0}` | A text-only workload must zero every modality, including `"video":0`. A modality left at its default reserves memory that the KV cache then does not get. |

Read the numbers vLLM actually gave you in its startup log instead of guessing:

```bash
docker logs <your-vllm-container> 2>&1 | rg "GPU KV cache size|Maximum concurrency"
```

`GPU KV cache size` is the total token budget; `Maximum concurrency for N tokens per request` is how
many full-length requests fit at once. If that number is below `--max-num-seqs`, the KV cache binds
first, not the sequence limit.

Measured on 2026-08-21 (160-token answers, about 1,700-word prompts): 12 concurrent requests finished
in about 7.1 s against 6.7 s for one, an 11.3x throughput gain with flat per-request latency. A
single stream leaves the GPU mostly idle; parallelism is nearly free until a limit above binds.

### App side

| Limit | Where | Default | Effect |
|-------|-------|---------|--------|
| Summary slices in parallel | `services/llm_summarization.py` (`max_workers = min(num_chunks, 4)`) | 4, fixed in code | A long transcript is summarized in slices; at most 4 are in flight per summary, so one summary never uses more than 4 vLLM sequences. |
| Chat streams per user | `chat.limits.max_concurrent_streams` (`core/chat_defaults.py`) | 6 | Simultaneous streaming answers one user can hold open. Edit in the admin chat settings. |
| NLP Celery worker | `--concurrency ${NLP_CONCURRENCY:-4}` (`docker-compose.yml`) | 4 | Summaries and other LLM tasks that run at once. Total sequences wanted is roughly `NLP_CONCURRENCY x 4` for summaries. |

Worked example: with `--max-num-seqs 16`, the NLP worker at 4 and 4 slices per summary asks vLLM for
up to 16 sequences, exactly the server ceiling. Raise `NLP_CONCURRENCY` past 4 only after raising
`--max-num-seqs` (and checking "Maximum concurrency" above still covers it); otherwise the extra
tasks just queue inside vLLM and per-summary latency rises with no throughput gain.

If vLLM runs out of memory, reduce `--max-num-seqs` or `--gpu-memory-utilization`. For slow first
tokens add `--enable-prefix-caching`, and for requests that time out raise `--swap-space`.

For evaluation runs, `scripts/bench/run-summary-eval.sh --concurrency N` applies the same reasoning to the
summary-quality harness. See [Testing](../developer-guide/testing.md#summary-evaluation-concurrency).

## Celery Worker Tuning

### Worker Configuration

Each worker type has different concurrency and lifecycle settings:

| Worker | Queue(s) | Concurrency | max-tasks-per-child | Rationale |
|--------|----------|-------------|---------------------|-----------|
| GPU | `gpu` | 1 | 100,000 | Sequential GPU processing; keep models warm |
| Download | `download` | 5 | 10 | I/O-bound; restart frequently to release file handles |
| CPU | `cpu,utility,voiceprint-upgrade` | 8 | 20 | CPU-bound; restart to prevent memory leaks |
| Redaction | `redaction` | 2 | 200 | Content-redaction scans; runs under `nice` |
| Cloud ASR | `cloud-asr` | 16 | 50 | Waiting on cloud provider responses |
| NLP | `nlp,celery` | 4 | 50 | LLM API calls; moderate concurrency |
| Embedding | `embedding` | 1 | 500 | Single model loaded; keep warm |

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

**GPU worker concurrency** should stay at 1 for most setups. The sequential pipeline (transcribe then diarize) is designed for single-task processing to manage VRAM. Only increase for high-VRAM GPUs (48 GB+) with thread pool mode.

**NLP worker concurrency** can be increased if your LLM provider handles concurrent requests well. With self-hosted vLLM, match this to `--max-num-seqs` on the LLM server.

### Prefetch Multiplier

Celery prefetches tasks by default, which causes uneven distribution for long-running GPU tasks. OpenTranscribe already sets `worker_prefetch_multiplier=1` in `backend/app/core/celery.py` for every worker; there is nothing to configure.

## Network & I/O

### Object store performance

The bundled object store (Silo, `minio` service) holds all uploaded media files. For large batch imports:

- Use SSD storage for the object store data volume
- Ensure the Docker volume is on a fast filesystem (ext4 or XFS on SSD)
- For NAS/NFS storage: mount with `noatime,async` for better write performance
- The default settings are sufficient for most deployments

### Model Cache Location

The engine's models (several GB) are cached on disk and loaded to the card on first use. Place the cache on fast storage:

```bash
# In .env
MODEL_CACHE_DIR=/path/to/fast/ssd/models
```

For NFS/NAS model storage: the initial model load will be slower (~30s vs ~5s on local SSD). This only affects cold starts and engine restarts; a loaded model stays resident until the governor evicts it.

## Benchmark Reference (v0.6.x baseline)

These figures are from the v0.4.0 to v0.6.x Python pipeline (faster-whisper with CTranslate2 `int8_float16`, and in-process pyannote), kept as history. They are not the engine's numbers and were measured on a different card (an NVIDIA RTX A6000, 49 GB); the one comparison of the two pipelines on the same card and the same files is in [Engine kernels](../developer-guide/engine-kernels.md#what-the-kernels-bought-measured), and the preliminary engine figures are in [Hardware requirements](../installation/hardware-requirements.md#recommended-configuration). All use one 3.3-hour recording (11,893s).

### Pipeline Performance

| Configuration | Total Time | Transcription | Diarization | Speaker Assignment |
|--------------|-----------|---------------|-------------|-------------------|
| Native pipeline (batch_size=32, beam=5) | **332s** | **105s** | **192s** | **0.5s** |

In that pipeline local word timestamps came from Whisper's cross-attention (DTW) and speakers were matched to words with an interval-tree lookup.

### Solo Processing Times by Duration (A6000)

| Audio Duration | Transcription | Diarization | Total |
|---------------|---------------|-------------|-------|
| 0.5 hours | 18.7s | 31.4s | 54.6s |
| 1.0 hours | 38.8s | 62.5s | 103.2s |
| 2.2 hours | 72.8s | 131.4s | 217.2s |
| 3.2 hours | 112.9s | 202.5s | 326.4s |
| 4.7 hours | 183.7s | 441.8s | 707.4s |

## Scaling Decision Matrix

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

The shipped compose files run **one** backend (it has a fixed `container_name`). On an
orchestrator you can run more, provided the deployment does three things:

1. **Migrations run once, before the rollout**, as a Job running `python -m app.startup.migrate`,
   and every API replica runs with `RUN_MIGRATIONS_ON_STARTUP=false`. Replicas then never race
   Alembic, and a replica that starts before the Job finishes answers 503 on `/health/ready`
   until the schema is at head (see [How migrations run](./upgrading.md#how-migrations-run)).
2. **All replicas share one Redis.** The startup steps that act on shared state
   (`search_index_maintenance`, the OpenSearch index repair, recovery and backfill dispatches,
   the media-bucket setup) are elected through Redis, so one replica per rollout runs each.
   The old warning on this page, that concurrent `search_index_maintenance` dispatches could
   corrupt a reindex, was about these steps before they were elected.
3. **Engine models are provisioned once.** Replicas share one `ENGINE_MODELS_DIR`; provision it
   once with `./scripts/ops/download-models.sh` before starting them, so replicas never write the
   same files, and check each engine with `./opentr.sh engine healthcheck --ready`.

Multi-replica operation is not yet part of the release test matrix. Scaling the **workers**
(`REDACTION_CONCURRENCY`, additional Celery worker replicas, `--gpu-scale` on a checkout's
`./opentr.sh start`) is still the first lever for throughput.

### When to Scale Vertically vs. Horizontally

**Scale vertically (upgrade hardware):**
- Moving from 8 GB to 24 GB GPU eliminates VRAM constraints for most files
- More system RAM improves PostgreSQL and OpenSearch caching
- NVMe SSD dramatically improves model loading and media I/O

**Scale horizontally (add workers):**
- Multiple GPU workers on separate GPUs for parallel transcription
- Additional CPU workers for utility tasks
- Separate machines for LLM inference (vLLM/Ollama on dedicated GPU)

**Use cloud APIs instead of self-hosting:**
- When GPU hardware cost exceeds API usage cost
- For occasional/bursty workloads that do not justify dedicated hardware
- Configure a provider in **Settings > LLM Provider Configuration** (or `LLM_PROVIDER` in `.env`)
