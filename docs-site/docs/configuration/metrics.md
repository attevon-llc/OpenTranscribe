---
title: "Metrics and alert rules"
description: "Metrics and alert rules"
---

Part of [Monitoring & Logging](../operations/monitoring.md).

### What the backend exposes

The backend instruments every HTTP request and database query and exposes them in Prometheus format. Two unauthenticated endpoints are mounted at the application root (next to `/health`), **not** under `/api` and **never proxied by nginx** — they are reachable only from inside the Docker network:

| Endpoint | Purpose |
|----------|---------|
| `GET /metrics` | Prometheus exposition format. Request latency/RPS/errors by route template, **DB queries per request** (the duplicate-call / N+1 detector), DB query latency, in-flight requests, cache hit/miss counters, Celery queue depth, and product counters (signups, uploads). Backup and media-mirror gauges are read from the database at most once a minute, not on every scrape. |
| `GET /metrics/queues` | Only the per-queue Celery gauges (`celery_queue_depth`, `celery_queue_reserved`, `celery_queue_orphaned`, `celery_queue_oldest_unacked_age_seconds`, `celery_queue_oldest_message_age_seconds`), in the same Prometheus text format — one Redis round trip (plus one read of run leases when a transcription stage is in flight), no database access. Point autoscalers that poll every few seconds here instead of at `/metrics`, whose full page renders every HTTP histogram series. Internal-only, like `/metrics`. |
| `GET /health/ready` | Readiness probe for load balancers / Kubernetes. Checks Postgres + Redis (critical → 503 if down) and OpenSearch + object store (degraded-but-ready). Returns `{"status": "ready", "checks": {...}}`. The Redis, OpenSearch and object-storage checks are each bounded at 2 s (one attempt), and the migration head is computed once per process, so a probe stays cheap and cannot hang on one slow dependency. `/health/ready` runs its probes on a dedicated one-thread limiter and a dedicated one-connection Postgres engine (application name `opentranscribe-api-probe`), and serves a snapshot cached for `READINESS_CACHE_SECONDS` (default 2), so a busy replica does not answer 503 because the request pool or threadpool is full. Pool saturation is reported as `checks.db_pool` (`checked_out/capacity`) and is never critical. `GET /health` (static 200, no dependency, no thread) is the liveness endpoint; `GET /health/live` is an alias of it. |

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
| `service_token_requests_total` | Counter | `outcome` (`ok`, `invalid`, `expired`, `revoked`, `owner_inactive`, `rate_limited`, `scope_refused`, `route_refused`, `concurrency_limited`). One per request that presents a service token; no token label. |

:::note[Route labels use the route **template** (e.g. `/api/files/{file_id}`), never the raw path or query string — this bounds cardinality and keeps tokens/PII out of metrics. `user_id`/`org_id` are written to the JSON **access log** only, never as Prometheus labels.]
:::

:::info[Worker-side product events (transcription outcomes, processed minutes, watch-source imports) happen in Celery workers, whose Prometheus registries are never scraped. Those are dashboarded from the database via Grafana's PostgreSQL datasource (the Product dashboard below), not from Prometheus counters.]
:::

## Alerting rules and Alertmanager

| Alert | Fires when |
|-------|-----------|
| `BackendDown`, `HostMetricsDown`, `AlertmanagerDown` | `up == 0` for the backend, node-exporter or Alertmanager job |
| `WorkerMetricsTargetDown` | a worker stops answering on `WORKER_METRICS_PORT` while other workers still do (quiet when the port is not enabled at all) |
| `DiskSpaceLow` | under 10% free on a real filesystem for 10 minutes |
| `CeleryQueueBacklog`, `CeleryQueueStarved` | a queue holds more than 50 pending tasks for 15 minutes, or its oldest message has waited over 30 minutes |
| `SecurityStateDegraded` | `security_state_degraded_total` increased in the last 10 minutes |
| `HttpServerErrorRate` | more than 5% of API requests returned 5xx over 5 minutes, sustained for 10 minutes, and only while traffic is above 0.1 requests per second (a near-idle instance does not page on a handful of failures) |
| `BackupStale` | the last successful database backup is older than 1.5 times the longest gap of `backup.schedule` (36 hours for the daily default, 10.5 days for a weekly schedule), via the `backup_stale_after_seconds` gauge. Silent until a first backup has succeeded and while backups are disabled |
| `AuditSpoolDegraded` | `audit_spool_total{result="degraded"}` increased in the last 10 minutes: audit events could not be recorded in the outbox and were indexed on the request (see [Governance audit outbox](../operations/audit-outbox.md#governance-audit-outbox)) |
| `AuditOutboxStuck` | `audit_outbox_stuck_events > 0` for 5 minutes (see [Governance audit outbox](../operations/audit-outbox.md#governance-audit-outbox)) |
