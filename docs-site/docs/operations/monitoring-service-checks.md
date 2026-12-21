---
title: "Check services, containers, GPU, database and search"
description: "Check services, containers, GPU, database and search"
---

Part of [Monitoring & Logging](./monitoring.md).

## Service Health Checks

Every service in OpenTranscribe has a Docker health check. These are defined in `docker-compose.yml` and automatically monitored by Docker.

| Service | Container | Health Check | Interval | What It Verifies |
|---------|-----------|-------------|----------|------------------|
| PostgreSQL | `opentranscribe-postgres` | `pg_isready -U postgres` | 5s | Database accepts connections |
| Object store (Silo) | `opentranscribe-minio` | `curl -f http://localhost:9000/minio/health/live` | 5s | Object storage API is responsive |
| Redis | `opentranscribe-redis` | `redis-cli ping` (with auth if configured) | 5s | Cache/broker responds to PING |
| OpenSearch | `opentranscribe-opensearch` | `curl -sS http://localhost:9200` | 5s | Search cluster is reachable |
| Backend | `opentranscribe-backend` | `python3 -I /app/scripts/http_probe.py --connect-timeout 2 --max-time 4 http://localhost:8080/health/ready` (`curl -sf` on an image without the probe) | 10s | The API is serving, PostgreSQL and Redis answer, and the database schema is at head |
| GPU Worker | `opentranscribe-celery-worker` | `python3 scripts/celery_pool_healthcheck.py gpu-transcription@$HOSTNAME` | 30s | Worker answers `inspect stats` **and** its child pool is alive (not a dead pool or respawn storm, issue #631) |
| Download Worker | `opentranscribe-celery-download-worker` | `python3 scripts/celery_pool_healthcheck.py media-downloader@$HOSTNAME` | 30s | Worker is connected and processing downloads |
| CPU Worker | `opentranscribe-celery-cpu-worker` | `python3 scripts/celery_pool_healthcheck.py cpu-processor@$HOSTNAME` | 30s | Worker handles CPU-bound tasks |
| NLP Worker | `opentranscribe-celery-nlp-worker` | `python3 scripts/celery_pool_healthcheck.py ai-nlp@$HOSTNAME` | 30s | Worker handles LLM/NLP tasks |
| Embedding Worker | `opentranscribe-celery-embedding-worker` | `python3 scripts/celery_pool_healthcheck.py search-indexer@$HOSTNAME` | 30s | Worker handles search embedding tasks |
| Redaction Worker | `opentranscribe-celery-redaction` | `python3 scripts/celery_pool_healthcheck.py redaction@$HOSTNAME` | 30s | Worker handles content-redaction scans |
| Cloud ASR Worker | `opentranscribe-celery-cloud-asr-worker` | `python3 scripts/celery_pool_healthcheck.py cloud-asr@$HOSTNAME` | 30s | Worker handles cloud ASR provider calls |
| Celery Beat | `opentranscribe-celery-beat` | Newest `/app/celerybeat-schedule*` file modified < 300s ago | 30s | Scheduler is writing schedule file |
| Flower | `opentranscribe-flower` | `python3 -I /app/scripts/http_probe.py http://127.0.0.1:5555/${FLOWER_URL_PREFIX:-flower}/healthcheck` | 30s | Flower's own healthcheck endpoint responds |

Check all health statuses at once:

```bash
docker ps --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"
```

## Docker Container Monitoring

### Resource Usage

```bash
# Live resource usage for all containers
docker stats

# One-shot snapshot
docker stats --no-stream

# Specific container
docker stats opentranscribe-celery-worker
```

### Restart Counts

Frequent restarts indicate instability (often OOM kills or crash loops):

```bash
# Check restart counts
docker inspect --format='{{.Name}}: {{.RestartCount}}' $(docker ps -aq) 2>/dev/null | sort -t: -k2 -nr

# Check if a container was OOM killed
docker inspect --format='{{.Name}}: OOMKilled={{.State.OOMKilled}}' $(docker ps -aq) 2>/dev/null
```

### Container Events

```bash
# Watch for container start/stop/die events
docker events --filter 'type=container' --format '{{.Time}} {{.Actor.Attributes.name}} {{.Action}}'
```

## GPU Monitoring

### nvidia-smi

```bash
# One-shot GPU status
nvidia-smi

# Continuous monitoring (updates every 1 second)
watch -n 1 nvidia-smi

# Compact output with utilization and memory
nvidia-smi --query-gpu=index,name,utilization.gpu,memory.used,memory.total,temperature.gpu --format=csv,noheader,nounits
```

### Key GPU Metrics

| Metric | Normal Range | Warning Threshold |
|--------|-------------|-------------------|
| GPU Utilization | 80-100% during transcription | Sustained 0% with queued tasks |
| VRAM Usage (idle) | ~5.5 GB (models loaded) | N/A |
| VRAM Usage (transcription) | +300-400 MB above idle | N/A |
| VRAM Usage (diarization) | +1-11 GB (scales with audio length) | >90% of total VRAM |
| Temperature | 40-80 C | >85 C sustained |

## Database Monitoring

### PostgreSQL

```bash
# Connection count
docker exec opentranscribe-postgres psql -U postgres -d opentranscribe -c \
  "SELECT count(*) as connections FROM pg_stat_activity;"

# Active queries
docker exec opentranscribe-postgres psql -U postgres -d opentranscribe -c \
  "SELECT pid, state, query_start, query FROM pg_stat_activity WHERE state = 'active';"

# Table sizes
docker exec opentranscribe-postgres psql -U postgres -d opentranscribe -c \
  "SELECT relname AS table, pg_size_pretty(pg_total_relation_size(relid)) AS size
   FROM pg_catalog.pg_statio_user_tables ORDER BY pg_total_relation_size(relid) DESC LIMIT 10;"

# Slow queries (if pg_stat_statements is enabled)
docker exec opentranscribe-postgres psql -U postgres -d opentranscribe -c \
  "SELECT calls, mean_exec_time::numeric(10,2) AS avg_ms, query
   FROM pg_stat_statements ORDER BY mean_exec_time DESC LIMIT 5;"

# Cache hit ratio (should be >95%)
docker exec opentranscribe-postgres psql -U postgres -d opentranscribe -c \
  "SELECT round(100.0 * sum(blks_hit) / nullif(sum(blks_hit + blks_read), 0), 2) AS cache_hit_ratio
   FROM pg_stat_database WHERE datname = 'opentranscribe';"
```

### Connection Limits

The default `max_connections` is 200 (configurable via `PG_MAX_CONNECTIONS` in `.env`). Monitor connection usage to avoid exhaustion -- each backend instance, Celery worker, and Flower connection consumes a slot.

## OpenSearch Monitoring

```bash
# Cluster health (green/yellow/red)
curl -s http://localhost:5180/_cluster/health | python3 -m json.tool

# Index stats (document counts, sizes)
curl -s http://localhost:5180/_cat/indices?v

# Node stats (JVM heap, disk, CPU)
curl -s http://localhost:5180/_nodes/stats/jvm,os,fs | python3 -m json.tool

# Pending tasks
curl -s http://localhost:5180/_cluster/pending_tasks | python3 -m json.tool

# ML model status (neural search)
curl -s http://localhost:5180/_plugins/_ml/models/_search -H 'Content-Type: application/json' \
  -d '{"query":{"match_all":{}}}'
```

### OpenSearch Health Status

| Status | Meaning | Action |
|--------|---------|--------|
| **green** | All shards assigned | Normal operation |
| **yellow** | Primary shards OK, replicas unassigned | Expected in single-node deployments |
| **red** | Some primary shards unassigned | Investigate immediately -- data may be unavailable |

## Key Metrics to Watch

| Metric | How to Check | Warning Threshold | Action |
|--------|-------------|-------------------|--------|
| Disk space | `df -h` | Under 10% free | Clean old transcriptions, expand storage |
| GPU VRAM | `nvidia-smi` | >90% sustained | Lower concurrency (`GPU_SCALE_WORKERS`) or free the card; see [Engine](./engine-preview.md) |
| GPU temperature | `nvidia-smi` | >85 C | Improve cooling, reduce workload |
| `gpu` queue depth + reserved | Flower dashboard, or `celery_queue_depth{queue="gpu"} + celery_queue_reserved{queue="gpu"}` | >20 pending+reserved | Add GPU workers or upgrade GPU |
| PostgreSQL connections | `pg_stat_activity` | >80% of max_connections | Increase `PG_MAX_CONNECTIONS` |
| OpenSearch heap | `_nodes/stats/jvm` | Old generation large relative to heap (a high instantaneous percentage alone is usually uncollected garbage) | See [`circuit_breaking_exception`](./logs-and-flower.md#circuit_breaking_exception-is-usually-not-heap-exhaustion) before raising `OPENSEARCH_JAVA_OPTS` |
| Redis memory | `redis-cli info memory` | >80% of maxmemory | Increase limit or tune eviction |
| Container restarts | `docker inspect` | >3 in 1 hour | Check OOM kills, review logs |
| Celery task failures | Flower tasks tab | >5% failure rate | Review failed task args and exceptions |
| Object store disk usage | Object store console | Under 10% free | Archive old media, expand storage |
