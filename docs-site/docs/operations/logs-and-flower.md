---
title: "Logs and the Flower dashboard"
description: "Logs and the Flower dashboard"
---

Part of [Monitoring & Logging](./monitoring.md).

## Flower Dashboard

Flower provides real-time monitoring of all Celery workers and tasks.

**Access:** `/flower/` on the web UI (the **Queue Dashboard** button), or `http://localhost:5175/flower` on the host.
**Credentials:** through the web UI, none: nginx checks that your session is an admin's (`auth_request`) and then sends Flower its own Basic credential for you, so no browser password prompt appears and a non-admin gets 401. On the host port, Flower asks for user `admin` (set `FLOWER_USER` to change it) and the password in `FLOWER_PASSWORD` in `.env`. The installer generates a random one. There is no default password: a production install will not start while `FLOWER_PASSWORD` is unset or a known default such as `flower`.

The frontend container reads `FLOWER_USER` and `FLOWER_PASSWORD` when it starts and writes the header nginx sends (`frontend/docker-entrypoint.d/15-flower-basic-auth.sh`); the value is never part of the image. After changing `FLOWER_PASSWORD`, recreate both `flower` and `frontend`, or `/flower/` answers 401 from Flower until they agree.

### What to Monitor in Flower

| Tab | Key Metrics | What to Look For |
|-----|-------------|------------------|
| **Dashboard** | Active/processed/failed task counts | Failed count increasing, active count stuck |
| **Workers** | Online workers, task counts per worker | Workers offline, uneven task distribution |
| **Tasks** | Task state, runtime, args | Tasks stuck in STARTED for too long, repeated failures |
| **Queues** | Queue depth per queue | Messages backing up in `gpu` queue |
| **Broker** | Redis connection status | Broker connectivity issues |

### Queue Architecture

Each workload type has its own queue and worker (`gpu`, `download`, `cpu`, `redaction`, `cloud-asr`,
`nlp`, and `embedding`). The queue-to-worker
table with default concurrency is in
[Performance Tuning: Worker Configuration](../configuration/workers-and-queues.md#worker-configuration).

### Flower Configuration

Flower is configured with these operational settings in `docker-compose.yml`:

- `--max_tasks=10000` -- retains last 10,000 tasks in the dashboard
- `--persistent=True` -- persists task history to `/app/flower.db`
- `--purge_offline_workers=600` -- removes offline workers after 10 minutes
- `--natural_time=True` -- displays human-readable timestamps
- `--inspect_timeout=10000` -- widens the `celery inspect` broadcast's reply deadline from
  Flower's 1 s default to 10 s, so a GPU worker mid model-load can still answer a
  `?refresh=1` request (see the caveat under "Integration with External Monitoring" below —
  issue [#609](https://github.com/attevon-llc/OpenTranscribe/issues/609))

## Log Management

### Log Locations

All services log to Docker's logging driver (default: `json-file`). Read them with `./opentranscribe.sh logs <service>`, `docker compose logs`, or `docker logs`.

```bash
# All services
docker compose logs -f

# Specific service (with timestamps)
docker compose logs -f --timestamps backend

# Last 100 lines from GPU worker
docker logs --tail 100 opentranscribe-celery-worker

# With the management script (checkout: ./opentr.sh logs ...)
./opentranscribe.sh logs backend
./opentranscribe.sh logs celery-worker
```

### Log Levels

| Service | Default Level | Environment Variable |
|---------|--------------|---------------------|
| Backend (FastAPI) | `info` | `LOG_LEVEL` |
| Celery Workers | `info` | Set in `command:` (e.g., `--loglevel=info`) |
| Flower | `info` | Set in `command:` |
| PostgreSQL | `notice` | PostgreSQL config |
| OpenSearch | `info` | OpenSearch config |

### What to Look For in Logs

| Service | Log Pattern | Indicates |
|---------|------------|-----------|
| Engine | `RESOURCE_EXHAUSTED` | A job cannot fit in the GPU's VRAM budget; see [GPU out of memory](./runbooks-processing.md#runbook-gpu-out-of-memory-oom) |
| Engine | `model loaded` / `model unloaded` | A model took or gave back VRAM (lease, time and what it evicted) |
| Backend | `Alembic migration` | Database schema migration on startup |
| Backend | `Model registered` | OpenSearch neural model initialization (legacy `opensearch` embedding provider only) |
| Download Worker | `yt-dlp` errors | Media download failures (auth, geo-restriction) |
| NLP Worker | `LLM provider` errors | LLM API failures (timeout, rate limit, auth) |
| OpenSearch | `circuit_breaking_exception` | **Check which breaker before adding heap** — see below |

### `circuit_breaking_exception` is usually NOT heap exhaustion

The obvious remedy — raise `OPENSEARCH_JAVA_OPTS` — is frequently the wrong one, and
this table used to recommend it unconditionally. Measured on a cluster that was
failing whole bulk loads with
`circuit_breaking_exception: Memory Circuit Breaker is open`:

| | |
|---|---|
| heap when failing | 89% |
| heap moments later | 2.43 GB / 4.00 GB |
| **old gen (live working set)** | **382 MB** |
| young gen | 2,094 MB |
| `transcript_chunks` index | 11,502 docs, 36 MB |

That is a **false trip**. The message comes from **ML Commons**, which refuses
inference when *instantaneous* JVM heap-used exceeds
`plugins.ml_commons.jvm_heap_memory_threshold`. Heap-used includes uncollected
young-generation garbage, and bulk indexing allocates faster than G1 collects — so a
cluster with a 382 MB working set reads as exhausted until a collection runs. Adding
heap does not move a percentage.

**Identify the breaker first.** They are different subsystems with different fixes:

```bash
curl -s localhost:5180/_nodes/stats/breaker | jq '.nodes[].breakers'   # OpenSearch's own
curl -s localhost:5180/_plugins/_knn/stats   | jq '{cb: .circuit_breaker_triggered}'
curl -s localhost:5180/_cat/nodes?v'&'h=name,heap.percent,ram.percent
curl -s localhost:5180/_cat/allocation?v      # rule out a disk watermark
```

- All OpenSearch breakers `tripped: 0` **and** k-NN `circuit_breaker_triggered: false`
  → it is ML Commons. `configure_ml_settings` sets that threshold to 95; if you see
  this anyway, the heap really may be short.
- k-NN `circuit_breaker_triggered: true` → the HNSW graph cache is full. That one is a
  genuine capacity signal.
- Disk near a watermark → `cluster_block_exception`, not a memory problem at all.

More heap is the answer only when the **old generation** is genuinely large relative
to the heap. Young-gen pressure is not exhaustion.
