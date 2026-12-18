---
title: Monitoring & Logging
description: System monitoring, log management, and alerting best practices
---

OpenTranscribe ships a **self-hosted observability stack**: Prometheus and Grafana scraping a native FastAPI `/metrics` endpoint, plus structured JSON access logs. No third-party telemetry leaves your infrastructure. For distributed traces see [Observability](./observability.md).

## Built-in Metrics & Dashboards

What the backend exposes: see [Metrics and alert rules](../configuration/metrics.md).

### Several API workers

The backend runs `UVICORN_WORKERS` processes (default 2). `/metrics` aggregates them in the Prometheus client's multiprocess mode: counters and histograms are summed, `http_requests_in_flight` and the `db_pool_*` gauges are summed over live workers, and the queue and backup gauges report the latest scrape. A restarted worker keeps its counts but loses its in-flight and pool values. Process, GC and platform collectors are per process and are not on the aggregated page. `pg_stat_activity` rows named `opentranscribe-api` count the API's connections from Postgres.

### Starting the stack

The Prometheus + Grafana overlay is **optional** and started with a single flag:

```bash
./opentr.sh start dev --with-monitoring
```

This loads `deploy/compose/services/docker-compose.monitoring.yml` and brings up:

| Service | URL | Notes |
|---------|-----|-------|
| Prometheus | http://localhost:5186 | 15s scrape of `backend:8080/metrics`; 15-day retention |
| Grafana | http://localhost:5185 | Login `admin` / `$GRAFANA_PASSWORD` (default `admin`) |
| Alertmanager | http://localhost:5188 | Delivers the alerting rules below; override the port with `ALERTMANAGER_PORT` |
| node-exporter | internal only | Host filesystem metrics for the disk alert |

All containers run `no-new-privileges` and `restart: unless-stopped`, with read-only config mounts and named data volumes; Grafana anonymous access and self-signup are off. Override the host ports with `PROMETHEUS_PORT`, `GRAFANA_PORT` and `ALERTMANAGER_PORT`, and the password with `GRAFANA_PASSWORD`, in `.env`.

The ports are published on **`127.0.0.1` only**: Prometheus has no authentication (and runs with `--web.enable-lifecycle`) and Grafana's fallback password is `admin`. To reach them from another machine, use a reverse proxy that authenticates; do not change the binding. Under `start dev --fresh <name> --port-offset N --with-monitoring` the containers are `otfresh-<name>-prometheus` / `-grafana` and both ports are offset by `N`. Without the flag the overlay adds nothing to the base services.

Verify: Prometheus **Status → Targets** shows `opentranscribe-backend` UP; Grafana **Dashboards → OpenTranscribe** lists the dashboards.

### Dashboard tour

Four dashboards are provisioned into the **OpenTranscribe** folder:

{/*shot: grafana-dashboards*/}
{/*shot: grafana-backend-ops*/}

**OpenTranscribe — Pipeline Stage Timing** (`pipeline-stages.json`): per-stage p50/p95/p99, each stage's share of wall time, runs per minute by outcome and the failure ratio. Per-file detail is the waterfall on the file page.

**OpenTranscribe — Load Test** (`load.json`): web tier, API pool, Postgres, Redis, queues and containers during a [load run](../developer-guide/performance-testing.md#concurrent-users); needs the `load-monitoring` exporters.

**OpenTranscribe — Backend Ops** (`opentranscribe.json`, Prometheus): request latency p50/p95/p99 by route (buckets run to 600 s so long uploads do not saturate p99), requests per second and 5xx rate, requests in flight (watch it near the DB pool ceiling), **DB queries per request p95 by route** (a route that jumps to dozens is doing N+1 or repeated lookups), DB query latency, cache hit ratio by cache, Celery queue depth by queue (pending only; `celery_queue_reserved` is on `/metrics` without a panel; autoscale on depth plus reserved, since depth alone trends to zero as the fleet saturates, and `GET /metrics/queues` serves an autoscaler), and signup and upload rates.

### Per-task worker metrics

The backend's `/metrics` sees queues, not tasks. Set `WORKER_METRICS_PORT` and every Celery worker
serves `celery_task_total{task, outcome}` and `celery_task_runtime_seconds{task}` on that port (see
[Environment variables → Worker Task Metrics](../configuration/environment-variables.md#worker-task-metrics)).
The bundled Prometheus scrapes `:9808` on every worker service under the job `opentranscribe-workers`,
so set `WORKER_METRICS_PORT=9808` and recreate the workers to see them; with it unset those targets are
simply down. Useful queries:

- failure ratio per task: `sum by (task) (rate(celery_task_total{outcome="failure"}[15m])) / sum by (task) (rate(celery_task_total[15m]))`
- p95 run time per task: `histogram_quantile(0.95, sum by (task, le) (rate(celery_task_runtime_seconds_bucket[1h])))`

### Queue wait: how long work waits before a worker starts it

Every task message is stamped with its publish time (header `x-ot-published-at`, wall clock):

| Metric | Type | Labels | Served by |
|--------|------|--------|-----------|
| `celery_task_queue_wait_seconds` | Histogram (0.1 s to 2 h) | `queue`, `task` | each worker on `WORKER_METRICS_PORT`: work that has **started** (`now - published_at`, clamped at 0; a countdown or ETA is measured from when the task became due) |
| `celery_task_queue_wait_missing_total` | Counter | `queue` | each worker: started messages with no stamp (an older version during a rolling upgrade) |
| `celery_queue_oldest_message_age_seconds` | Gauge | `queue` | the backend, `/metrics` and `/metrics/queues`: work **still waiting**, sampled at scrape time (0 when empty or unstamped; a broker error never fails the scrape) |

`queue` and `task` are bounded (configured names or `other`). Keep hosts NTP-synchronised: the stamp is the producer's clock, so skew shifts every observation. A redelivered message keeps its original stamp, so its wait includes the failed attempt; a retry gets a fresh stamp.

- p95 wait per queue: `histogram_quantile(0.95, sum by (queue, le) (rate(celery_task_queue_wait_seconds_bucket[15m])))`
- starvation alert: `max by (queue) (celery_queue_oldest_message_age_seconds) > 1800`

### Per-stage pipeline timing

Each pipeline stage records one observation per run, success or failure. **Logs** get one `TIMING: stage=asr outcome=success seconds=12.345 task_id=<id> file_id=<id>` line (`-` where unknown; ids appear in logs only). **Metrics**, served by every worker with `WORKER_METRICS_PORT` set: `pipeline_stage_duration_seconds` (histogram, 50 ms to 2 h; label `stage`) and `pipeline_stage_total` (counter; `stage`, `outcome`). `stage` is one of the values below or `other`; no file, user or task id is ever a label.

| `stage` | Runs on | What it covers |
|---|---|---|
| `preprocess` | CPU worker | fetch the media, extract 16 kHz audio, stage it for the engine |
| `asr` | cloud-asr worker | the cloud ASR provider call |
| `diarization`, `speaker_assignment`, `finalize`, `speaker_embedding` | transcription worker | speaker detection (or the wait for it), assigning speakers to words, writing segments and speakers, embedding and profile matching |
| `postprocess` | CPU worker | completion, speaker matching, downstream dispatch; a result that reports an error counts as `failure` |
| `search_indexing` | embedding worker | chunk-level search indexing |

Word timestamps come from the decoder, so there is no alignment stage.

- p95 per stage: `histogram_quantile(0.95, sum by (stage, le) (rate(pipeline_stage_duration_seconds_bucket[1h])))`
- failure ratio per stage: `sum by (stage) (rate(pipeline_stage_total{outcome="failure"}[15m])) / sum by (stage) (rate(pipeline_stage_total[15m]))`

#### Persisted stage records

Every stage run is also stored in `pipeline_stage_record` (task, file, stage, `source` `python` or `engine`, start, `duration_ms`, `outcome`, `device`, and `audio_seconds` where speed scales with audio length), written in one batch when the task's timing flushes and deleted with the file. Engine jobs store the engine's own stage timings (`queue`, `fetch`, `decode`, `vad`, `asr`, `diarization`, `embed`, `assemble`, `redact`) as `engine` rows. The realtime factor is `audio_seconds / (duration_ms / 1000)`. To summarise a set of files (runs, failures, median, p95, max, total seconds, mean realtime factor per stage; `--json`, `--csv`):

```bash
scripts/bench/stage_timing_report.py <file-uuid> [<file-uuid> ...] [--files-from uuids.txt] --csv stages.csv
```

`./opentr.sh bench parity` scores a finished benchmark run against the parity thresholds; `--engine-metrics` records the engine's `eff.*` counters (see `--help`).

### Worker-loss metrics (alert on these, never scale on them)

`celery_queue_reserved` counts only work a live worker holds. A transcription stage left unacknowledged by a dead worker is reported in **`celery_queue_orphaned`**; the orphan reaper requeues it (where it counts as depth) within about a minute.

| Alert | Expression | Meaning |
|---|---|---|
| Orphans not being reaped | `max(celery_queue_orphaned) > 0` for 5 min | the `system.reclaim_orphaned_deliveries` beat task is not running |
| Lost runs | `transcription_runs_without_lease > 0` for 5 min | in-flight transcriptions neither running nor queued |
| Stuck delivery | `celery_queue_oldest_unacked_age_seconds` above your longest stage | a held message is older than any legitimate run |
| Poison input | `transcription_files_infra_requeued > 0` | a file lost its worker `TRANSCRIPTION_INFRA_REQUEUE_ALERT_THRESHOLD` times |

### Superseded task rows

A task row can stay `pending` or `in_progress` after a newer run of the same step completed for the file. `system.health_check` (every 10 minutes) marks such rows `failed` with the reason `superseded by <task id>`. `task_rows_superseded_active` (API `/metrics`) is what the next sweep will resolve: alert if it stays above zero for 15 minutes. `task_rows_superseded_total{task_type}` is a worker counter, served on `WORKER_METRICS_PORT`. The database allows one active task row per file and task type; starting a step again supersedes the older row.

The governance audit outbox and its metrics: [Audit record integrity](./audit-outbox.md#governance-audit-outbox). Recovery settings: [Task Recovery](./task-recovery.md#task-recovery).

**OpenTranscribe — Product & Usage** (`product.json`, mixed datasources): signups by method and uploads by source (Prometheus `user_signups_total`, `files_uploaded_total`); DAU/WAU from distinct `user_id` in `refresh_token` (a token is minted per login); files completed and transcription minutes per day, files by status and the current error and orphaned count, from `media_file` and `file_pipeline_timing`. Worker-side product events are tracked this way, without Prometheus.

### The PostgreSQL datasource (read-only role for production)

The Product dashboard reads the database directly through a provisioned Grafana **PostgreSQL datasource** (UID `opentranscribe-pg`). In dev it reuses the stack's Postgres credentials for convenience. **In production, point it at a dedicated read-only role** instead of the application superuser. Create one as a superuser against the OpenTranscribe database and grant it read access (including future tables):

```sql
CREATE ROLE grafana_ro LOGIN PASSWORD 'CHANGE_ME_strong_password';

GRANT CONNECT ON DATABASE opentranscribe TO grafana_ro;
GRANT USAGE ON SCHEMA public TO grafana_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO grafana_ro;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO grafana_ro;
```

Then set the datasource's user and password to `grafana_ro` (it is provisioned `editable: true`: **Connections → Data sources**, or via the `POSTGRES_*` variables the overlay forwards). OpenTranscribe does not create this role.

### Per-user / per-tenant analysis via JSON access logs

Set `LOG_FORMAT=json` (in `.env`, then recreate the backend container — env changes need a recreate, not just a restart) to emit one structured JSON object per request on the `access` logger. Each line carries `user_id`, `org_id` (null in the self-hosted edition), `request_id`, `route` (template), `method`, `status`, `duration_ms`, `db_query_count`, and `client_ip`.

Prometheus omits `user_id` (cardinality), so per-user and per-tenant analysis (DAU/WAU by tenant, onboarding funnels by route template, request volumes) lives in these logs. In `text` mode (the default) the same fields are folded into a readable one-liner.

```bash
./opentr.sh logs backend | grep '"message": "request"' | jq -r '.route' | sort | uniq -c | sort -rn | head
```

### AWS / cloud notes

The stack ports to managed services unchanged: Amazon Managed Prometheus scrapes the internal `backend:8080/metrics` (keep `/metrics` off any public ingress), Amazon Managed Grafana imports the dashboard JSONs (the Product dashboard needs a PostgreSQL datasource with the read-only role), and CloudWatch Logs Insights queries the `LOG_FORMAT=json` access lines. Point a load balancer or Kubernetes `readinessProbe` at `/health/ready` and the `livenessProbe` at `/health`, which depends on nothing.

Service Health Checks, Docker Container Monitoring, GPU Monitoring, Database Monitoring, OpenSearch Monitoring, Key Metrics to Watch: see [Check services, containers, GPU, database and search](./monitoring-service-checks.md).

Flower Dashboard, Log Management: see [Logs and the Flower dashboard](./logs-and-flower.md).

## Integration with External Monitoring

The exporters below add host, GPU and data-store metrics the in-app `/metrics` does not cover.

### Prometheus + Grafana (host / infra exporters)

- **Node Exporter**: Install on the host for CPU, memory, disk, and network metrics
- **NVIDIA GPU Exporter**: Use [dcgm-exporter](https://github.com/NVIDIA/dcgm-exporter) for GPU metrics in Prometheus format
- **PostgreSQL Exporter**: Use [postgres_exporter](https://github.com/prometheus-community/postgres_exporter) pointed at the exposed PostgreSQL port
- **Redis Exporter**: Use [redis_exporter](https://github.com/oliver006/redis_exporter) for Redis metrics
- **OpenSearch**: OpenSearch exposes `/_prometheus/metrics` via the [prometheus-exporter plugin](https://github.com/aiven/prometheus-exporter-plugin-for-opensearch)
- **Flower**: its JSON API (`http://flower:5555/api/workers`, `http://flower:5555/api/tasks`) can feed a custom exporter. `http://flower:5555/api/workers` without `?refresh=1` is a snapshot cached at Flower's start and never refreshed (issue [#609](https://github.com/attevon-llc/OpenTranscribe/issues/609)), so a worker that was still starting when Flower booted stays absent; pass `?refresh=1` on every poll (Flower waits up to `--inspect_timeout`, 10 s here).
- **Docker**: Use [cAdvisor](https://github.com/google/cadvisor) for per-container resource metrics

### Other monitoring stacks

Use the vendor's Docker and NVIDIA GPU integrations, and point database integrations at the loopback-published ports (PostgreSQL 5176, Redis 5177, OpenSearch 5180). To ship logs, set `LOG_FORMAT=json` and collect Docker's `json-file` output, or use the `syslog` logging driver.

## Alerting rules and Alertmanager

Prometheus loads `deploy/monitoring/prometheus/rules/opentranscribe.yml` and sends firing alerts to the bundled Alertmanager. The rule list is on [Metrics and alert rules](../configuration/metrics.md#alerting-rules-and-alertmanager).

**Delivery.** Alertmanager posts to `/internal/alertmanager/webhook`, which notifies every admin, so the endpoint requires `Authorization: Bearer <token>`. Set `ALERTMANAGER_WEBHOOK_TOKEN` in `.env` (`openssl rand -hex 32`); the same value reaches Alertmanager as a compose secret and the backend as an environment variable. With it unset the endpoint refuses every request. The proxy denies `/internal/` outright. Add receivers (email, Slack, PagerDuty) in `deploy/monitoring/alertmanager/alertmanager.yml`.

**Testing the rules.** Every alert has a `promtool test rules` case that fires and one that stays quiet (`deploy/monitoring/prometheus/tests/`). `scripts/guards/check-prometheus-rules.sh` runs `promtool` and `amtool` from the digest-pinned images the overlay deploys; CI runs it in the pre-commit job.

**Health probes.** The backend Docker healthcheck calls `/health/ready`, so it reports unhealthy when PostgreSQL or Redis is unreachable. Every log line carries the request id (`[<request id>]` in `text`, `request_id` in `json`).

## Not covered by a shipped alert

These conditions have no shipped rule; alert on them with your own rules or exporters:

| Condition | Severity | Detection | Recommended Action |
|-----------|----------|-----------|-------------------|
| GPU memory refusals | High | `RESOURCE_EXHAUSTED` with `device_bytes` in the engine log | Free the card or lower concurrency; the engine refuses a job that cannot fit instead of failing midway |
| OpenSearch red status | Critical | `_cluster/health` API | Check disk space, review shard allocation |
| PostgreSQL connections >80% of `PG_MAX_CONNECTIONS` | Medium | `pg_stat_activity` (postgres exporter) | See [Scaling and sizing](./scaling-and-sizing.md#3-size-the-database-connection-budget); check connection leaks |
| Redis memory >80% | Medium | `redis-cli info memory` (redis exporter) | Increase maxmemory, review eviction policy |
| Task failure rate >5% | Medium | Flower dashboard | Review failed task exceptions |
| GPU temperature >85 C | High | `nvidia-smi` or dcgm-exporter | Improve cooling, throttle workload |
| Celery worker offline >5 min | High | Flower workers tab (`WorkerMetricsTargetDown` only fires when `WORKER_METRICS_PORT` is enabled) | Check container logs, restart worker |
