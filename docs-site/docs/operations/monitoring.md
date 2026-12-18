---
title: Monitoring & Logging
description: System monitoring, log management, and alerting best practices
---

OpenTranscribe runs as a multi-service Docker Compose application with GPU-accelerated AI processing, background task queues, and several data stores. Effective monitoring ensures reliable operation and early detection of issues.

OpenTranscribe ships with a **built-in, fully self-hosted observability stack** — Prometheus + Grafana scraping a native FastAPI `/metrics` endpoint, plus structured JSON access logs. There is no Google Analytics or third-party SaaS telemetry: all metrics stay on your infrastructure. The sections immediately below cover this built-in stack; later sections cover the standing operational tooling (Flower, health checks, `nvidia-smi`, log management) and how to plug into external monitoring (CloudWatch, Datadog, etc.).

## Built-in Metrics & Dashboards

What the backend exposes: see [Metrics and alert rules](../configuration/metrics.md).

### Several API workers

The backend runs `UVICORN_WORKERS` processes (default 2). `/metrics` aggregates all of them with the Prometheus client's multiprocess mode: counters and histograms are summed, `http_requests_in_flight` and the `db_pool_*` gauges are summed over live workers, and the queue and backup gauges report the most recent scrape's value. A restarted worker keeps its counts in the totals (rates stay correct) but its in-flight and pool values are dropped. The default process, GC and platform collectors are per process and are not on the aggregated page. With `UVICORN_WORKERS=1` (and in dev) the page is the plain single-process registry. Pool and `application_name` of the API connections: `pg_stat_activity` rows named `opentranscribe-api` count the API's connections from Postgres itself.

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

All containers run `no-new-privileges`, `restart: unless-stopped`, with read-only config mounts and named data volumes. Grafana anonymous access and self-signup are disabled. Override the host ports with `PROMETHEUS_PORT` / `GRAFANA_PORT` and the password with `GRAFANA_PASSWORD` in `.env`.

The host ports are published on **`127.0.0.1` only**, matching how the base compose file treats everything that isn't the app itself. Prometheus has no authentication at all (and runs with `--web.enable-lifecycle`), and Grafana's fallback password is `admin`, so neither belongs on `0.0.0.0`. To reach them from another machine, put them behind a reverse proxy that does authentication — don't change the binding.

Under `./opentr.sh start dev --fresh <name> --port-offset N --with-monitoring`, the containers become `otfresh-<name>-prometheus` / `-grafana` and both ports are offset by `N`, so a throwaway stack gets its own monitoring instead of colliding with the main one.

Omit the flag and the stack runs completely unchanged — the overlay adds nothing to the base services.

Verify after start: Prometheus → **Status → Targets** shows `opentranscribe-backend` UP; Grafana → **Dashboards → OpenTranscribe** lists the dashboards and renders data after you click around the app.

### Dashboard tour

Four dashboards are auto-provisioned into the **OpenTranscribe** folder:

**OpenTranscribe — Pipeline Stage Timing** (`pipeline-stages.json`, Prometheus datasource): per-stage p50 / p95 / p99 of `pipeline_stage_duration_seconds`, each stage's share of pipeline wall time, runs per minute by outcome and the failure ratio, with a stage selector. Per-file detail is the waterfall on the file page.

**OpenTranscribe — Load Test** (`load.json`, Prometheus datasource): the web tier, API pool, Postgres, Redis, queues and per-service containers during a [load run](../developer-guide/performance-testing.md#concurrent-users). It needs the `load-monitoring` exporters.

**OpenTranscribe — Backend Ops** (`opentranscribe.json`, Prometheus datasource):

- **Request latency p50 / p95 / p99 by route** — `histogram_quantile(...)` over `http_request_duration_seconds_bucket`. The histogram buckets run out to 600s so long uploads don't saturate p99 at `+Inf`.
- **Requests per second by route** and **5xx error rate** (fraction of all requests).
- **Requests in flight** — a stat panel off `http_requests_in_flight`; watch this near the DB pool ceiling.
- **DB queries per request — p95 by route** — the duplicate-call radar. A route whose p95 jumps to dozens of queries is doing N+1 or repeated identical lookups within one request.
- **DB query latency p99 / p95** and **cache hit ratio by cache** (split by the `redis` / `settings` cache label).
- **Celery queue depth by queue** (summed across priority sub-keys). `celery_queue_depth`
  stays pending-only for this panel's existing meaning; the newer `celery_queue_reserved`
  (tasks a worker has picked up and not yet acknowledged — prefetched, or RUNNING under
  `acks_late=True`) is exposed on `/metrics` but has no panel of its own yet. Autoscale on
  `celery_queue_depth + celery_queue_reserved` — depth alone trends to zero as the fleet
  saturates. `GET /metrics/queues` serves the queue gauges for an autoscaler.
- **Signups / uploads rate** product counters (API-process events).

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

Queue depth says how many messages are waiting, not for how long. Every task message is stamped
with its publish time (header `x-ot-published-at`, wall clock), and two metrics read it:

| Metric | Type | Labels | Served by |
|--------|------|--------|-----------|
| `celery_task_queue_wait_seconds` | Histogram | `queue`, `task` | each worker on `WORKER_METRICS_PORT` — work that has **started** |
| `celery_task_queue_wait_missing_total` | Counter | `queue` | each worker on `WORKER_METRICS_PORT` |
| `celery_queue_oldest_message_age_seconds` | Gauge | `queue` | the backend, `GET /metrics` and `GET /metrics/queues` (port 8080) — work **still waiting** |

- **`celery_task_queue_wait_seconds`** is observed when a worker starts a task: `now - published_at`,
  clamped at 0. Buckets: 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300, 600, 1200, 1800, 3600,
  7200 seconds. A task published with a countdown or ETA is measured from when it became due, not
  from when it was published.
- **`celery_task_queue_wait_missing_total`** counts started messages that carried no stamp — published
  by an older version during a rolling upgrade. They are not observed in the histogram.
- **`celery_queue_oldest_message_age_seconds`** is sampled at scrape time: the oldest message at the
  head of each queue's broker lists (one `LINDEX` per priority sub-list, in the same Redis round trip
  as `celery_queue_depth`). 0 when the queue is empty or its oldest message is unstamped. A broker
  error never fails the scrape.
- **Labels are bounded.** `queue` is one of the configured queue names or `other`; `task` is the
  registered task name or `other` (as for `celery_task_total`).

Caveats:

- **Clock skew.** The publish time comes from the producer's clock (API or another worker) and is
  compared with the worker's or backend's clock. Keep hosts NTP-synchronised; skew shifts every
  observation, and a producer clock running ahead is clamped to 0.
- **Redelivery.** A message put back on the queue after its worker was lost (or its visibility
  timeout expired) is the same message with its original stamp, so its wait includes the failed
  attempt. A **retry** is a new message and gets a fresh stamp, so each retry's wait is its own.

Useful queries:

- p95 wait per queue: `histogram_quantile(0.95, sum by (queue, le) (rate(celery_task_queue_wait_seconds_bucket[15m])))`
- starvation alert: `max by (queue) (celery_queue_oldest_message_age_seconds) > 1800`

### Per-stage pipeline timing

Each processing-pipeline stage records one observation per run, whether it succeeds or fails,
in two places.

**Logs.** One line per stage run, carrying the same `TIMING:` marker as the free-text timing
lines, so `grep "TIMING:"` picks it up:

```text
TIMING: stage=asr outcome=success seconds=12.345 task_id=<task id> file_id=<file id>
```

`task_id` and `file_id` are `-` where the stage cannot see them. They appear in logs only.

**Metrics.** Served by every worker with `WORKER_METRICS_PORT` set, next to the per-task
metrics above:

| Metric | Type | Labels |
|---|---|---|
| `pipeline_stage_duration_seconds` | histogram (50 ms to 2 h) | `stage` |
| `pipeline_stage_total` | counter | `stage`, `outcome` (`success`, `failure`) |

`stage` is always one of the values below, or `other` for a name the code does not know, so the
label set is fixed. No file, user or task id is ever a label.

| `stage` | Runs on | What it covers |
|---|---|---|
| `preprocess` | CPU worker | fetch the media, extract 16 kHz audio, stage it for the GPU task |
| `asr` | cloud-asr worker | the cloud ASR provider call |
| `diarization` | GPU worker | speaker diarization; when it overlaps with ASR, the time still spent waiting for it |
| `speaker_assignment` | GPU worker | assigning diarized speakers to transcript words |
| `finalize` | GPU worker | resegment/merge and writing segments and speakers to the database |
| `speaker_embedding` | GPU worker | speaker embedding extraction and profile matching (one observation per attempt) |
| `postprocess` | CPU worker | completion, speaker matching, downstream dispatch |
| `search_indexing` | embedding worker | chunk-level search indexing |

There is no separate alignment stage: word timestamps come from the decoder itself. A
`postprocess` run whose result reports an error counts as `failure` even though it did not
raise. Useful queries:

- p95 per stage: `histogram_quantile(0.95, sum by (stage, le) (rate(pipeline_stage_duration_seconds_bucket[1h])))`
- share of pipeline time per stage: `sum by (stage) (rate(pipeline_stage_duration_seconds_sum[1h]))`
- failure ratio per stage: `sum by (stage) (rate(pipeline_stage_total{outcome="failure"}[15m])) / sum by (stage) (rate(pipeline_stage_total[15m]))`

#### Persisted stage records

The metrics above say how stages behave in aggregate; they cannot say what happened to one file.
Every stage run is also stored in the `pipeline_stage_record` table (one row per run: task, file,
stage, `source` `python` or `engine`, start, `duration_ms`, `outcome`, `device` `cpu` or `gpu`,
and `audio_seconds` for the stages whose speed scales with audio length). Rows are written once,
in one batch, when the task's timing is flushed; they go with the file when it is deleted. When
an engine runs a job, its own stage timings (`queue`, `fetch`, `decode`, `vad`, `asr`,
`diarization`, `embed`, `assemble`, `redact`) are stored as `engine` rows, with the host-device
transfer and decode figures in `extra`.

The realtime factor of a run is `audio_seconds / (duration_ms / 1000)`:

```sql
SELECT stage, source, round((audio_seconds / (duration_ms / 1000.0))::numeric, 1) AS rtf
FROM pipeline_stage_record
WHERE file_id = :file_id AND audio_seconds IS NOT NULL AND duration_ms > 0
ORDER BY started_at, id;
```

`./opentr.sh bench parity` scores a finished benchmark run against the parity thresholds and,
with `--engine-metrics`, records the engine's efficiency counters (`eff.*`) from its `/metrics`
page; run `./opentr.sh bench parity --help` for the flags.

To summarize the stage records of a set of files (after a benchmark run, or any batch), use the
report CLI. It reads `GET /api/files/{uuid}/stage-timings` and prints runs, failures, median, p95,
max, total seconds and mean realtime factor per stage; `--json` and `--csv` export the rows:

```bash
scripts/bench/stage_timing_report.py <file-uuid> [<file-uuid> ...] [--files-from uuids.txt] --csv stages.csv
```

### Worker-loss metrics (alert on these, never scale on them)

`celery_queue_reserved` counts only work a live worker holds. A transcription stage left
unacknowledged by a worker that died (no live lease) is reported in **`celery_queue_orphaned`**
instead — it used to count as reserved for up to the 6 h visibility timeout, keeping autoscaled
GPU capacity up with nothing to run. The orphan reaper puts it back on its queue (where it counts
as depth) within about a minute, so:

| Alert | Expression | Meaning |
|---|---|---|
| Orphans not being reaped | `max(celery_queue_orphaned) > 0` for 5 min | the `system.reclaim_orphaned_deliveries` beat task is not running |
| Lost runs | `transcription_runs_without_lease > 0` for 5 min | in-flight transcriptions neither running nor queued; recovery should clear them within minutes |
| Stuck delivery | `celery_queue_oldest_unacked_age_seconds` above your longest expected stage | a held message is older than any legitimate run |
| Poison input | `transcription_files_infra_requeued > 0` | a file has lost its worker `TRANSCRIPTION_INFRA_REQUEUE_ALERT_THRESHOLD` times |

### Superseded task rows

A task row can stay `pending` or `in_progress` after a newer run of the same step has completed
for the same file (a late write from the older run reopened it). The periodic health check
(`system.health_check`, every 10 minutes) marks such rows `failed` with the reason
`superseded by <task id>` before it does anything else.

| Metric | Meaning |
|---|---|
| `task_rows_superseded_active` | gauge on the API `/metrics`: rows the next sweep will resolve, from the same query the sweep uses; alert if it stays above zero for longer than 15 minutes (the sweep is not running) |
| `task_rows_superseded_total{task_type}` | rows resolved, by task type; a counter incremented in the Celery worker, so it is served on the worker metrics port (`WORKER_METRICS_PORT`), not by the API |

The database also allows only one active (`pending` or `in_progress`) task row per file and task
type. Starting a step again supersedes the file's older active row of that step.

The governance audit outbox (how audit events reach OpenSearch, and its two metrics) is described in [Audit record integrity](./audit-outbox.md#governance-audit-outbox).

Recovery behaviour and its settings: [Environment variables → Task Recovery](./task-recovery.md#task-recovery).

**OpenTranscribe — Product & Usage** (`product.json`, mixed datasources):

- **Signups over time by method** and **uploads over time by source** — from Prometheus (`user_signups_total`, `files_uploaded_total`).
- **DAU / WAU** and **daily active users** — distinct `user_id` from the `refresh_token` table (a refresh token is minted per login), via the PostgreSQL datasource.
- **Files completed per day**, **transcription minutes processed per day** (`file_pipeline_timing.audio_duration_s`), and **files by status over time** / **current error+orphaned count** — straight from `media_file` / `file_pipeline_timing`. This is how worker-side product events are tracked without Prometheus.

### The PostgreSQL datasource (read-only role for production)

The Product dashboard reads the database directly through a provisioned Grafana **PostgreSQL datasource** (UID `opentranscribe-pg`). In dev it reuses the stack's Postgres credentials for convenience. **In production, point it at a dedicated read-only role** instead of the application superuser. Create one (idempotently) and grant it read access:

```sql
-- Run once against the OpenTranscribe database, as a superuser.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'grafana_ro') THEN
    CREATE ROLE grafana_ro LOGIN PASSWORD 'CHANGE_ME_strong_password';
  END IF;
END
$$;

GRANT CONNECT ON DATABASE opentranscribe TO grafana_ro;
GRANT USAGE ON SCHEMA public TO grafana_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO grafana_ro;
-- Make future tables readable too:
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO grafana_ro;
```

Then set the datasource's user/password to `grafana_ro` (the datasource is provisioned `editable: true`, so you can repoint it from **Connections → Data sources** in the Grafana UI, or pass `grafana_ro` credentials via the `POSTGRES_*` env vars the overlay forwards). OpenTranscribe does **not** create this role for you — provision it deliberately as part of your production setup.

### Per-user / per-tenant analysis via JSON access logs

Set `LOG_FORMAT=json` (in `.env`, then recreate the backend container — env changes need a recreate, not just a restart) to emit one structured JSON object per request on the `access` logger. Each line carries `user_id`, `org_id` (null in the self-hosted edition), `request_id`, `route` (template), `method`, `status`, `duration_ms`, `db_query_count`, and `client_ip`.

Because Prometheus deliberately omits `user_id` (cardinality), this is where per-user and per-tenant analysis lives — DAU/WAU by tenant, onboarding funnels (first login → first upload → first transcript view, by route template), and per-user request volumes. Pipe the logs into any log-analytics tool:

```bash
# Quick local analysis: top routes by request count today
./opentr.sh logs backend | grep '"message": "request"' | jq -r '.route' | sort | uniq -c | sort -rn | head
```

In `text` mode (the default) the same fields are folded into a human-readable one-liner, so logs stay readable without JSON tooling.

### AWS / cloud notes

The built-in stack is portable to managed AWS services with no code change: Amazon Managed Prometheus
scrapes the same internal `backend:8080/metrics` endpoint (keep `/metrics` off any public ingress),
Amazon Managed Grafana imports both dashboard JSONs as they are (the Product dashboard's PostgreSQL
panels need a PostgreSQL datasource with the read-only role above), and CloudWatch Logs Insights
queries the `LOG_FORMAT=json` access lines (`user_id`, `org_id`, `route`, `duration_ms`). Point a load
balancer or Kubernetes `readinessProbe` at `/health/ready` and the `livenessProbe` at `/health`, which
depends on nothing, so an overloaded replica is not restarted.

Service Health Checks, Docker Container Monitoring, GPU Monitoring, Database Monitoring, OpenSearch Monitoring, Key Metrics to Watch: see [Check services, containers, GPU, database and search](./monitoring-service-checks.md).

Flower Dashboard, Log Management: see [Logs and the Flower dashboard](./logs-and-flower.md).

## Integration with External Monitoring

OpenTranscribe ships with a built-in Prometheus + Grafana stack for application-level metrics (see [Built-in Metrics & Dashboards](#built-in-metrics--dashboards) above). The exporters below complement it with host, GPU, and data-store metrics that the in-app `/metrics` endpoint does not cover.

### Prometheus + Grafana (host / infra exporters)

- **Node Exporter**: Install on the host for CPU, memory, disk, and network metrics
- **NVIDIA GPU Exporter**: Use [dcgm-exporter](https://github.com/NVIDIA/dcgm-exporter) for GPU metrics in Prometheus format
- **PostgreSQL Exporter**: Use [postgres_exporter](https://github.com/prometheus-community/postgres_exporter) pointed at the exposed PostgreSQL port
- **Redis Exporter**: Use [redis_exporter](https://github.com/oliver006/redis_exporter) for Redis metrics
- **OpenSearch**: OpenSearch exposes `/_prometheus/metrics` via the [prometheus-exporter plugin](https://github.com/aiven/prometheus-exporter-plugin-for-opensearch)
- **Flower**: Flower exposes a JSON API at /api/workers and /api/tasks that can be scraped by a custom exporter. ⚠️ **/api/workers without `?refresh=1` is a one-shot snapshot cached at Flower's own process startup and is never refreshed on a timer** (issue [#609](https://github.com/attevon-llc/OpenTranscribe/issues/609)) — a worker that was still starting up when Flower booted (importing torch/whisperx, or preloading GPU models) is absent from the unrefreshed endpoint permanently, so a scraper that never passes `refresh=1` will under-report the worker fleet forever, not just during a brief startup race. A scraper polling on an interval should pass `?refresh=1` on every poll (Flower awaits the broadcast server-side before responding, up to `--inspect_timeout`, 10 s by default here) rather than trusting the cache.
- **Docker**: Use [cAdvisor](https://github.com/google/cadvisor) for per-container resource metrics

### Other monitoring stacks

Use the vendor's Docker integration for container metrics and its NVIDIA GPU integration for GPU
metrics, and point database integrations at the loopback-published ports (PostgreSQL 5176, Redis 5177,
OpenSearch 5180). To ship logs, set `LOG_FORMAT=json` and collect Docker's `json-file` output with
your agent, or configure Docker's `syslog` logging driver to forward to a central collector.

## Alerting rules and Alertmanager

The monitoring overlay ships working alerting, not just metrics. Prometheus loads
`deploy/monitoring/prometheus/rules/opentranscribe.yml`
([alerting rules](https://prometheus.io/docs/prometheus/latest/configuration/alerting_rules/)) and
sends firing alerts to the bundled Alertmanager
([configuration](https://prometheus.io/docs/alerting/latest/configuration/)).

| Alert | Fires when |
|-------|-----------|
| `BackendDown`, `HostMetricsDown`, `AlertmanagerDown` | `up == 0` for the backend, node-exporter or Alertmanager job |
| `WorkerMetricsTargetDown` | a worker stops answering on `WORKER_METRICS_PORT` while other workers still do (quiet when the port is not enabled at all) |
| `DiskSpaceLow` | under 10% free on a real filesystem for 10 minutes |
| `CeleryQueueBacklog`, `CeleryQueueStarved` | a queue holds more than 50 pending tasks for 15 minutes, or its oldest message has waited over 30 minutes |
| `SecurityStateDegraded` | `security_state_degraded_total` increased in the last 10 minutes |
| `HttpServerErrorRate` | more than 5% of API requests returned 5xx over 5 minutes, sustained for 10 minutes, and only while traffic is above 0.1 requests per second (a near-idle instance does not page on a handful of failures) |
| `BackupStale` | the last successful database backup is older than 1.5 times the longest gap of `backup.schedule` (36 hours for the daily default, 10.5 days for a weekly schedule), via the `backup_stale_after_seconds` gauge. Silent until a first backup has succeeded and while backups are disabled |
| `AuditSpoolDegraded` | `audit_spool_total{result="degraded"}` increased in the last 10 minutes: audit events could not be recorded in the outbox and were indexed on the request (see [Governance audit outbox](./audit-outbox.md#governance-audit-outbox)) |
| `AuditOutboxStuck` | `audit_outbox_stuck_events > 0` for 5 minutes (see [Governance audit outbox](./audit-outbox.md#governance-audit-outbox)) |

**Delivery.** Alertmanager posts to the backend at `/internal/alertmanager/webhook`, which turns
firing alerts into notifications for every admin. Because one request notifies every admin, the
endpoint requires `Authorization: Bearer <token>`. Set `ALERTMANAGER_WEBHOOK_TOKEN` in `.env`
(`openssl rand -hex 32`); the same value reaches Alertmanager as a compose secret and the backend as
an environment variable. With it unset the endpoint refuses every request. The proxy in
`nginx/site.conf.template` denies `/internal/` outright, and Alertmanager reaches the backend over the
compose network. Add further receivers (email, Slack, PagerDuty) in `deploy/monitoring/alertmanager/alertmanager.yml`.

**Testing the rules.** Every alert has a [`promtool test rules`](https://prometheus.io/docs/prometheus/latest/configuration/unit_testing_rules/)
case that fires and one that stays quiet (`deploy/monitoring/prometheus/tests/`). Run
`scripts/guards/check-prometheus-rules.sh` to run `promtool check config`, `check rules`, `test rules` and
`amtool check-config` from the same digest-pinned images the overlay deploys; CI runs it in the
pre-commit job.

**Health probes.** The backend container's Docker healthcheck calls `/health/ready`, so it reports
unhealthy when PostgreSQL or Redis is unreachable, not only when the process is down.

**Request ids in logs.** Every log line carries the request id, in both `LOG_FORMAT=text`
(`[<request id>]`, `-` outside a request) and `LOG_FORMAT=json` (`request_id`).

## Not covered by a shipped alert

The overlay's rules above cover backend, host, queue, error-rate, backup and audit conditions. These
conditions have no shipped rule; alert on them with your own rules or exporters:

| Condition | Severity | Detection | Recommended Action |
|-----------|----------|-----------|-------------------|
| GPU memory refusals | High | `RESOURCE_EXHAUSTED` with `device_bytes` in the engine log | Free the card or lower concurrency; the engine refuses a job that cannot fit instead of failing midway |
| OpenSearch red status | Critical | `_cluster/health` API | Check disk space, review shard allocation |
| PostgreSQL connections >80% of `PG_MAX_CONNECTIONS` | Medium | `pg_stat_activity` (postgres exporter) | See [Scaling and sizing](./scaling-and-sizing.md#3-size-the-database-connection-budget); check connection leaks |
| Redis memory >80% | Medium | `redis-cli info memory` (redis exporter) | Increase maxmemory, review eviction policy |
| Task failure rate >5% | Medium | Flower dashboard | Review failed task exceptions |
| GPU temperature >85 C | High | `nvidia-smi` or dcgm-exporter | Improve cooling, throttle workload |
| Celery worker offline >5 min | High | Flower workers tab (`WorkerMetricsTargetDown` only fires when `WORKER_METRICS_PORT` is enabled) | Check container logs, restart worker |
