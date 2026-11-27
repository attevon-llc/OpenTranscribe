---
sidebar_position: 4
title: Monitoring & Logging
description: System monitoring, log management, and alerting best practices
---

# Monitoring & Logging

OpenTranscribe runs as a multi-service Docker Compose application with GPU-accelerated AI processing, background task queues, and several data stores. Effective monitoring ensures reliable operation and early detection of issues.

OpenTranscribe ships with a **built-in, fully self-hosted observability stack** — Prometheus + Grafana scraping a native FastAPI `/metrics` endpoint, plus structured JSON access logs. There is no Google Analytics or third-party SaaS telemetry: all metrics stay on your infrastructure. The sections immediately below cover this built-in stack; later sections cover the standing operational tooling (Flower, health checks, `nvidia-smi`, log management) and how to plug into external monitoring (CloudWatch, Datadog, etc.).

## Built-in Metrics & Dashboards

### What the backend exposes

The backend instruments every HTTP request and database query and exposes them in Prometheus format. Two unauthenticated endpoints are mounted at the application root (next to `/health`), **not** under `/api` and **never proxied by nginx** — they are reachable only from inside the Docker network:

| Endpoint | Purpose |
|----------|---------|
| `GET /metrics` | Prometheus exposition format. Request latency/RPS/errors by route template, **DB queries per request** (the duplicate-call / N+1 detector), DB query latency, in-flight requests, cache hit/miss counters, Celery queue depth, and product counters (signups, uploads). Backup and media-mirror gauges are read from the database at most once a minute, not on every scrape. |
| `GET /metrics/queues` | Only the per-queue Celery gauges (`celery_queue_depth`, `celery_queue_reserved`, `celery_queue_orphaned`, `celery_queue_oldest_unacked_age_seconds`, `celery_queue_oldest_message_age_seconds`), in the same Prometheus text format — one Redis round trip (plus one read of run leases when a transcription stage is in flight), no database access. Point autoscalers that poll every few seconds here instead of at `/metrics`, whose full page renders every HTTP histogram series. Internal-only, like `/metrics`. |
| `GET /health/ready` | Readiness probe for load balancers / Kubernetes. Checks Postgres + Redis (critical → 503 if down) and OpenSearch + MinIO (degraded-but-ready). Returns `{"status": "ready", "checks": {...}}`. The Redis, OpenSearch and object-storage checks are each bounded at 2 s (one attempt), and the migration head is computed once per process, so a probe stays cheap and cannot hang on one slow dependency. `/health/ready` runs its probes on a dedicated one-thread limiter and a dedicated one-connection Postgres engine (application name `opentranscribe-api-probe`), and serves a snapshot cached for `READINESS_CACHE_SECONDS` (default 2), so a busy replica does not answer 503 because the request pool or threadpool is full. Pool saturation is reported as `checks.db_pool` (`checked_out/capacity`) and is never critical. `GET /health` (static 200, no dependency, no thread) is the liveness endpoint; `GET /health/live` is an alias of it. |

Key metric names (stable; dashboards are built against these):

| Metric | Type | Labels |
|--------|------|--------|
| `http_request_duration_seconds` | Histogram | `method`, `route`, `status` |
| `http_requests_total` | Counter | `method`, `route`, `status` (5xx rate derived in Grafana) |
| `http_requests_in_flight` | Gauge | — |
| `event_loop_lag_seconds` | Histogram | — (how much later than scheduled the API event loop woke a 0.5 s sampler; rising lag means blocking code on the loop, as opposed to an exhausted DB or thread pool) |
| `db_query_duration_seconds` | Histogram | — (no statement/table labels — cardinality) |
| `db_queries_per_request` | Histogram | `method`, `route` |
| `db_pool_capacity`, `db_pool_checked_out`, `db_pool_overflow` | Gauge | — (the API's SQLAlchemy pools, updated from pool events and summed over the live API workers; `checked_out` at `capacity` means requests are waiting for a connection) |
| `db_connection_hold_seconds` | Histogram | `route` (seconds one request held pooled database connections, checkout to checkin; the measure of whether handlers hold a connection longer than they use it) |
| `api_overload_responses_total` | Counter | `cause` (`pool_timeout`, `statement_timeout`, `deadline`: requests answered `503` with `Retry-After` because the database side was overloaded; `pool_timeout` means no connection within `DB_POOL_TIMEOUT_SECONDS`, `statement_timeout` is `DB_STATEMENT_TIMEOUT_MS`, `deadline` is `REQUEST_DEADLINE_SECONDS`. Alert on a sustained rate: it is load being refused, not an error) |
| `cache_operations_total` | Counter | `cache` (`redis`/`settings`), `result` (`hit`/`miss`) |
| `celery_queue_depth` | Gauge | `queue` |
| `celery_queue_reserved` | Gauge | `queue` |
| `celery_queue_orphaned` | Gauge | `queue` |
| `celery_queue_oldest_unacked_age_seconds` | Gauge | `queue` |
| `celery_queue_oldest_message_age_seconds` | Gauge | `queue` |
| `transcription_runs_without_lease` | Gauge | — |
| `transcription_files_infra_requeued` | Gauge | — |
| `security_state_degraded_total` | Counter | `control`, `fallback` (`database`, `deny` or `local`). Incremented when a security control (revocation, lockout, MFA replay protection) cannot reach Redis and falls back. Alert on any increase. |
| `search_indexing_failures_total` | Counter | `reason` (`retrying`, `exhausted`, `terminal`). Incremented in the indexing task, so it is served on `WORKER_METRICS_PORT` when enabled. |
| `search_indexing_retries_total` | Counter | — (worker metrics port, like the failures counter) |
| `search_indexing_files_awaiting_reindex` | Gauge | — (API `/metrics`; completed files that are not yet searchable; alert if it stays above zero) |
| `user_signups_total` | Counter | `method` (`local`/`ldap`/`oidc`/`pki`/`proxy`/`saml`/`external`) |
| `files_uploaded_total` | Counter | `source` (`upload`/`url`) |
| `diarization_runs_total` | Counter | `backend` (`native`/`pyannote`), `reason` (`served`, `pinned`, or the cause of a fallback: `unreachable`, `timeout`, `backpressure`, `sidecar_not_ready`, `error`). Incremented in the GPU worker, so it is served on `WORKER_METRICS_PORT` when that is enabled. Alert on `backend="pyannote"` with any reason other than `pinned`. To make an unplanned fallback fail the task instead, turn on *Require Diarization Sidecar* in Settings → Speaker Identification (or set `ENGINE_DIARIZER_REQUIRE_SIDECAR=true`; the database setting wins). |

:::note[Route labels use the route **template** (e.g. `/api/files/{file_id}`), never the raw path or query string — this bounds cardinality and keeps tokens/PII out of metrics. `user_id`/`org_id` are written to the JSON **access log** only, never as Prometheus labels.]
:::

:::info[Worker-side product events (transcription outcomes, processed minutes, watch-source imports) happen in Celery workers, whose Prometheus registries are never scraped. Those are dashboarded from the database via Grafana's PostgreSQL datasource (the Product dashboard below), not from Prometheus counters.]
:::

### Several API workers

The backend runs `UVICORN_WORKERS` processes (default 2). `/metrics` aggregates all of them with the Prometheus client's multiprocess mode: counters and histograms are summed, `http_requests_in_flight` and the `db_pool_*` gauges are summed over live workers, and the queue and backup gauges report the most recent scrape's value. A restarted worker keeps its counts in the totals (rates stay correct) but its in-flight and pool values are dropped. The default process, GC and platform collectors are per process and are not on the aggregated page. With `UVICORN_WORKERS=1` (and in dev) the page is the plain single-process registry. Pool and `application_name` of the API connections: `pg_stat_activity` rows named `opentranscribe-api` count the API's connections from Postgres itself.

### Starting the stack

The Prometheus + Grafana overlay is **optional** and started with a single flag:

```bash
./opentr.sh start dev --with-monitoring
```

This loads `docker-compose.monitoring.yml` and brings up:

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

Verify after start: Prometheus → **Status → Targets** shows `opentranscribe-backend` UP; Grafana → **Dashboards → OpenTranscribe** lists both dashboards and renders data after you click around the app.

### Dashboard tour

Two dashboards are auto-provisioned into the **OpenTranscribe** folder:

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
| `vad` | GPU (or CPU) worker | voice-activity detection and feature extraction before the first decoded batch |
| `asr` | GPU (or CPU) worker | Whisper decoding, or the cloud ASR provider call |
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

### Governance audit outbox

Every audit event reaches OpenSearch through the `audit_outbox` table, so a slow or unavailable
OpenSearch never slows a request, and an event is not lost because OpenSearch is slow or down.

- **Governance events** (a comment added to a held file, placing or releasing a legal hold, a
  collection's visibility or membership changing) and the password sign-in's `auth.login.success`
  and `auth.session.created` events are written in the same transaction as the change. If the
  database cannot store the event, the change fails too.
- **All other events** (failed sign-ins, lockouts, MFA, logout, token refresh, administrative
  actions, exports, access refusals) are committed to the same table before the request returns,
  in a short transaction of their own on a small connection pool kept apart from the request
  pool, so they survive a rollback of the request that raised them. The audit log line (JSON or
  CEF) is written at once. If that write fails (the database is down or the audit pool is
  exhausted), the event is indexed on the request as before, with the fallback file behind it,
  and `audit_spool_total{result="degraded"}` counts it.

Delivery is one bulk request per batch of up to 100 rows. A background thread in each API process sends a batch right after an event is recorded, and the `audit.outbox_relay`
task retries every minute, with a delay that doubles from 30 seconds up to 5 minutes while the
audit log is unavailable. Each document is stored under the row's uuid and created only once, so
a resend never duplicates. An event appears in **Settings > Audit Logs** a moment after the
request, not before it. `AUDIT_LOG_ASYNC_INDEXING=false` restores indexing on the request thread
for the outcome events. Delivered rows are kept for 7 days, then deleted (the audit log holds
them).

| Metric | Meaning |
|---|---|
| `audit_spool_total{result}` | counter: outcome events recorded in the outbox (`spooled`) or, when that write failed, indexed on the request (`degraded`). A rising `degraded` count means PostgreSQL or its audit connection pool is unhealthy. |
| `audit_outbox_stuck_events` | gauge on the API `/metrics`: events committed more than 15 minutes ago that the audit log has not received, plus any it refused as malformed. Should be zero; alert if it stays above zero. The relay also logs the count at error level. The cause is in `audit_outbox.last_error`. |

Recovery behaviour and its settings: [Environment variables → Task Recovery](../configuration/environment-variables.md#task-recovery).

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

The built-in stack is portable to managed AWS services with no code change:

- **Amazon Managed Prometheus (AMP)** scrapes the identical `backend:8080/metrics` endpoint — point an AMP scraper or an ADOT/Prometheus agent (or a Kubernetes `podMonitor`) at it. Keep `/metrics` off any public Ingress; it is internal-only by design.
- **Amazon Managed Grafana (AMG)**: import both dashboard JSONs as-is. The Ops dashboard is pure PromQL (fully portable); the Product dashboard's PostgreSQL panels just need an AMG PostgreSQL datasource pointed at your RDS instance (use the read-only role above on RDS).
- **CloudWatch Logs**: set `LOG_FORMAT=json` and let Fluent Bit / the CloudWatch agent ship the structured access lines. **CloudWatch Logs Insights** then queries `user_id` / `org_id` / `route` / `duration_ms` directly for DAU/WAU and funnels.
- **Readiness**: switch your load balancer / Kubernetes `readinessProbe` from `/health` to `/health/ready` so traffic is only routed once Postgres and Redis are actually reachable. Keep `livenessProbe` on `/health`: it depends on nothing, so an overloaded replica is not restarted.

:::tip[Future tweak: uvicorn emits its own access log line next to OpenTranscribe's structured one (duplicate request lines). This is left as-is because changing the container `CMD` is a behavior change for existing log consumers; in production you can add `--no-access-log` to the uvicorn command to drop the duplicate and rely solely on the structured access logger.]
:::

## Monitoring Architecture

```mermaid
flowchart TB
    subgraph Services
        FE[Frontend]
        BE[Backend API]
        GW[GPU Worker]
        DW[Download Worker]
        CW[CPU Worker]
        NW[NLP Worker]
        EW[Embedding Worker]
        CB[Celery Beat]
    end

    subgraph Data Stores
        PG[(PostgreSQL)]
        OS[(OpenSearch)]
        RD[(Redis)]
        MN[(MinIO)]
    end

    subgraph Monitoring
        FL[Flower Dashboard]
        HC[Health Checks]
        DK[Docker Stats]
        NV[nvidia-smi]
        LG[Container Logs]
    end

    BE --> HC
    GW --> FL
    DW --> FL
    CW --> FL
    NW --> FL
    EW --> FL
    CB --> FL

    PG --> HC
    OS --> HC
    RD --> HC
    MN --> HC

    Services --> DK
    Services --> LG
    GW --> NV
```

## Service Health Checks

Every service in OpenTranscribe has a Docker health check. These are defined in `docker-compose.yml` and automatically monitored by Docker.

| Service | Container | Health Check | Interval | What It Verifies |
|---------|-----------|-------------|----------|------------------|
| PostgreSQL | `opentranscribe-postgres` | `pg_isready -U postgres` | 5s | Database accepts connections |
| MinIO | `opentranscribe-minio` | `curl -f http://localhost:9000/minio/health/live` | 5s | Object storage API is responsive |
| Redis | `opentranscribe-redis` | `redis-cli ping` (with auth if configured) | 5s | Cache/broker responds to PING |
| OpenSearch | `opentranscribe-opensearch` | `curl -sS http://localhost:9200` | 5s | Search cluster is reachable |
| Backend | `opentranscribe-backend` | `curl -f http://localhost:8080/health` | 10s | FastAPI app is serving requests |
| GPU Worker | `opentranscribe-celery-worker` | `python3 scripts/celery_pool_healthcheck.py gpu-transcription@$HOSTNAME` | 30s | Worker answers `inspect stats` **and** its child pool is alive (not a dead pool or respawn storm, issue #631) |
| Download Worker | `opentranscribe-celery-download-worker` | `python3 scripts/celery_pool_healthcheck.py media-downloader@$HOSTNAME` | 30s | Worker is connected and processing downloads |
| CPU Worker | `opentranscribe-celery-cpu-worker` | `python3 scripts/celery_pool_healthcheck.py cpu-processor@$HOSTNAME` | 30s | Worker handles CPU-bound tasks |
| NLP Worker | `opentranscribe-celery-nlp-worker` | `python3 scripts/celery_pool_healthcheck.py ai-nlp@$HOSTNAME` | 30s | Worker handles LLM/NLP tasks |
| Embedding Worker | `opentranscribe-celery-embedding-worker` | `python3 scripts/celery_pool_healthcheck.py search-indexer@$HOSTNAME` | 30s | Worker handles search embedding tasks |
| Redaction Worker | `opentranscribe-celery-redaction` | `python3 scripts/celery_pool_healthcheck.py redaction@$HOSTNAME` | 30s | Worker handles content-redaction scans |
| Cloud ASR Worker | `opentranscribe-celery-cloud-asr-worker` | `python3 scripts/celery_pool_healthcheck.py cloud-asr@$HOSTNAME` | 30s | Worker handles cloud ASR provider calls |
| Celery Beat | `opentranscribe-celery-beat` | Newest `/app/celerybeat-schedule*` file modified < 300s ago | 30s | Scheduler is writing schedule file |
| Flower | `opentranscribe-flower` | `curl -fs http://127.0.0.1:5555/${FLOWER_URL_PREFIX:-flower}/healthcheck` | 30s | Flower's own healthcheck endpoint responds |

Check all health statuses at once:

```bash
docker ps --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"
```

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

OpenTranscribe uses dedicated queues for different workload types:

| Queue | Worker | Concurrency (default) | Purpose |
|-------|--------|-------------|---------|
| `gpu` | `celery-worker` | 1 (`GPU_CONCURRENT_REQUESTS`) | Transcription + diarization (GPU-bound) |
| `download` | `celery-download-worker` | 5 (`DOWNLOAD_CONCURRENCY`) | Media URL downloads (I/O-bound) |
| `cpu,utility,cpu-transcribe` | `celery-cpu-worker` | 8 (`CPU_WORKER_CONCURRENCY`) | CPU-bound processing tasks |
| `redaction` | `celery-redaction` | 2 (`REDACTION_CONCURRENCY`) | Content-redaction scans |
| `cloud-asr` | `celery-cloud-asr-worker` | 16 (`CLOUD_ASR_CONCURRENCY`) | Cloud ASR provider calls |
| `nlp,celery` | `celery-nlp-worker` | 4 (`NLP_CONCURRENCY`) | LLM summarization, speaker ID |
| `embedding` | `celery-embedding-worker` | 1 | Search index embedding generation |

With the `--with-gpu-split` overlay the `gpu` queue is replaced by `gpu-transcribe` and `gpu-diarize`
(one worker each).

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

### VRAM Profiling

OpenTranscribe includes built-in VRAM profiling that uses NVML (not PyTorch) for accurate device-level memory tracking. This captures memory used by CTranslate2, which is invisible to `torch.cuda.memory_allocated()`.

Enable profiling:

```bash
# In .env
ENABLE_VRAM_PROFILING=true
```

View profiling results:

```bash
# Via Admin API
curl http://localhost:5174/api/admin/gpu-profiles

# Via profiling test script
./scripts/gpu-profile-test.sh --results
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

## Log Management

### Log Locations

All services log to Docker's logging driver (default: `json-file`). Access logs via `docker compose logs` or `docker logs`.

```bash
# All services
docker compose logs -f

# Specific service (with timestamps)
docker compose logs -f --timestamps backend

# Last 100 lines from GPU worker
docker logs --tail 100 opentranscribe-celery-worker

# Using opentr.sh
./opentr.sh logs backend
./opentr.sh logs celery-worker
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
| GPU Worker | `torch.cuda.OutOfMemoryError` | GPU VRAM exhausted -- reduce batch size or concurrency |
| GPU Worker | `VRAM Usage [...]` | Per-stage VRAM reporting (when profiling enabled) |
| Backend | `Alembic migration` | Database schema migration on startup |
| Backend | `Model registered` | OpenSearch neural model initialization |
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

## Key Metrics to Watch

| Metric | How to Check | Warning Threshold | Action |
|--------|-------------|-------------------|--------|
| Disk space | `df -h` | Under 10% free | Clean old transcriptions, expand storage |
| GPU VRAM | `nvidia-smi` | >90% sustained | Reduce `BATCH_SIZE`, lower concurrency |
| GPU temperature | `nvidia-smi` | >85 C | Improve cooling, reduce workload |
| `gpu` queue depth + reserved | Flower dashboard, or `celery_queue_depth{queue="gpu"} + celery_queue_reserved{queue="gpu"}` | >20 pending+reserved | Add GPU workers or upgrade GPU |
| PostgreSQL connections | `pg_stat_activity` | >80% of max_connections | Increase `PG_MAX_CONNECTIONS` |
| OpenSearch heap | `_nodes/stats/jvm` | Old generation large relative to heap (a high instantaneous percentage alone is usually uncollected garbage) | See [`circuit_breaking_exception`](#circuit_breaking_exception-is-usually-not-heap-exhaustion) before raising `OPENSEARCH_JAVA_OPTS` |
| Redis memory | `redis-cli info memory` | >80% of maxmemory | Increase limit or tune eviction |
| Container restarts | `docker inspect` | >3 in 1 hour | Check OOM kills, review logs |
| Celery task failures | Flower tasks tab | >5% failure rate | Review failed task args and exceptions |
| MinIO disk usage | MinIO Console | Under 10% free | Archive old media, expand storage |

## Integration with External Monitoring

OpenTranscribe ships with a built-in Prometheus + Grafana stack for application-level metrics (see [Built-in Metrics & Dashboards](#built-in-metrics--dashboards) above). The exporters below complement it with host, GPU, and data-store metrics that the in-app `/metrics` endpoint does not cover.

### Prometheus + Grafana (host / infra exporters)

- **Node Exporter**: Install on the host for CPU, memory, disk, and network metrics
- **NVIDIA GPU Exporter**: Use [dcgm-exporter](https://github.com/NVIDIA/dcgm-exporter) for GPU metrics in Prometheus format
- **PostgreSQL Exporter**: Use [postgres_exporter](https://github.com/prometheus-community/postgres_exporter) pointed at the exposed PostgreSQL port
- **Redis Exporter**: Use [redis_exporter](https://github.com/oliver006/redis_exporter) for Redis metrics
- **OpenSearch**: OpenSearch exposes `/_prometheus/metrics` via the [prometheus-exporter plugin](https://github.com/aiven/prometheus-exporter-plugin-for-opensearch)
- **Flower**: Flower exposes a JSON API at `/api/workers` and `/api/tasks` that can be scraped by a custom exporter. ⚠️ **`/api/workers` without `?refresh=1` is a one-shot snapshot cached at Flower's own process startup and is never refreshed on a timer** (issue [#609](https://github.com/attevon-llc/OpenTranscribe/issues/609)) — a worker that was still starting up when Flower booted (importing torch/whisperx, or preloading GPU models) is absent from the unrefreshed endpoint permanently, so a scraper that never passes `refresh=1` will under-report the worker fleet forever, not just during a brief startup race. A scraper polling on an interval should pass `?refresh=1` on every poll (Flower awaits the broadcast server-side before responding, up to `--inspect_timeout`, 10 s by default here) rather than trusting the cache.
- **Docker**: Use [cAdvisor](https://github.com/google/cadvisor) for per-container resource metrics

### Datadog / New Relic / Similar

- Use the vendor's Docker integration for container metrics
- Point database integrations at exposed ports (PostgreSQL 5176, Redis 5177, OpenSearch 5180)
- Use the NVIDIA GPU integration for GPU metrics
- Configure log collection from Docker's json-file driver

### Syslog / ELK

Configure Docker's logging driver to forward to syslog or a centralized log collector:

```json
{
  "log-driver": "syslog",
  "log-opts": {
    "syslog-address": "tcp://logserver:514",
    "tag": "opentranscribe/{{.Name}}"
  }
}
```

## Alerting rules and Alertmanager

The monitoring overlay ships working alerting, not just metrics. Prometheus loads
`monitoring/prometheus/rules/opentranscribe.yml`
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
| `AuditSpoolDegraded` | `audit_spool_total{result="degraded"}` increased in the last 10 minutes: audit events could not be recorded in the outbox and were indexed on the request (see [Governance audit outbox](#governance-audit-outbox)) |
| `AuditOutboxStuck` | `audit_outbox_stuck_events > 0` for 5 minutes (see [Governance audit outbox](#governance-audit-outbox)) |

**Delivery.** Alertmanager posts to the backend at `/internal/alertmanager/webhook`, which turns
firing alerts into notifications for every admin. Because one request notifies every admin, the
endpoint requires `Authorization: Bearer <token>`. Set `ALERTMANAGER_WEBHOOK_TOKEN` in `.env`
(`openssl rand -hex 32`); the same value reaches Alertmanager as a compose secret and the backend as
an environment variable. With it unset the endpoint refuses every request. The proxy in
`nginx/site.conf.template` denies `/internal/` outright, and Alertmanager reaches the backend over the
compose network. Add further receivers (email, Slack, PagerDuty) in `monitoring/alertmanager/alertmanager.yml`.

**Testing the rules.** Every alert has a [`promtool test rules`](https://prometheus.io/docs/prometheus/latest/configuration/unit_testing_rules/)
case that fires and one that stays quiet (`monitoring/prometheus/tests/`). Run
`scripts/check-prometheus-rules.sh` to run `promtool check config`, `check rules`, `test rules` and
`amtool check-config` from the same digest-pinned images the overlay deploys; CI runs it in the
pre-commit job.

**Health probes.** The backend container's Docker healthcheck calls `/health/ready`, so it reports
unhealthy when PostgreSQL or Redis is unreachable, not only when the process is down.

**Request ids in logs.** Every log line carries the request id, in both `LOG_FORMAT=text`
(`[<request id>]`, `-` outside a request) and `LOG_FORMAT=json` (`request_id`).

## Alerting Recommendations

Set up alerts for these critical conditions:

| Condition | Severity | Detection | Recommended Action |
|-----------|----------|-----------|-------------------|
| Service container down | Critical | Docker health check fails 3x | Auto-restart (Docker handles this), page if persists >5 min |
| GPU OOM | High | `torch.cuda.OutOfMemoryError` in GPU worker logs | Reduce `BATCH_SIZE`, check for concurrent diarization |
| Disk space under 10% | High | `df -h` or node exporter | Archive media, expand storage |
| `gpu` queue >50 tasks | Medium | `celery_queue_depth{queue="gpu"} > 50` (the `CeleryQueueBacklog` rule) | Scale GPU workers, prioritize batches |
| OpenSearch red status | Critical | `_cluster/health` API | Check disk space, review shard allocation |
| PostgreSQL connections >80% | Medium | `pg_stat_activity` | Increase `PG_MAX_CONNECTIONS`, check connection leaks |
| Redis memory >80% | Medium | `redis-cli info memory` | Increase maxmemory, review eviction policy |
| Task failure rate >5% | Medium | Flower dashboard | Review failed task exceptions |
| GPU temperature >85 C | High | `nvidia-smi` | Improve cooling, throttle workload |
| Celery worker offline >5 min | High | Flower workers tab | Check container logs, restart worker |
