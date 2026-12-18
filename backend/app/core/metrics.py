"""Prometheus metric collectors for the FastAPI backend.

All collectors are registered on the **default** ``prometheus_client.REGISTRY``
at import time, exactly once. The middleware (``app.middleware.observability``)
and the ``/metrics`` endpoint (``app.api.endpoints.system.metrics``) read these.

Cardinality rules (do NOT relitigate — bounded label sets only):
  - NEVER use ``user_id``, raw request paths, query strings, or SQL text as a
    label value. Routes are the post-routing **template** (e.g.
    ``/api/files/{file_id}``), which is bounded by the route table.
  - Per-user / per-org analytics live in the structured access log + the
    Grafana PostgreSQL datasource, never in Prometheus labels.

Single-process registry is valid because production runs ONE uvicorn process
(``backend/Dockerfile.prod`` CMD has no ``--workers``). If workers are ever
added, migrate to ``prometheus_client.multiprocess`` with a
``PROMETHEUS_MULTIPROC_DIR`` — a plain in-process registry would then under-
report (each worker scraped independently).

Worker-process trap: Celery workers have their own registries, and this
module's ``/metrics`` endpoint (the API process) never sees them. A counter
incremented inside a task is invisible HERE. Product counters here
(``user_signups_total``, ``files_uploaded_total``) are incremented at
API-process call sites only; worker-side product events are dashboarded from
the database instead. Per-task outcome counts and run times
(``celery_task_total``, ``celery_task_runtime_seconds``) are the worker's own,
recorded by ``app.core.worker_metrics`` and served by each worker on
``WORKER_METRICS_PORT`` (off by default). A worker with that port set runs
``prometheus_client`` in multiprocess mode, so a collector from this module
that a task updates is served on the worker's port as well -- but only there,
and only when it is enabled; do not build an API-side alert on it.

Test-reimport guard: importing this module twice in one process (some pytest
collection orders) would raise ``Duplicated timeseries``. Collectors are built
under a module-level ``_COLLECTORS_REGISTERED`` flag so a re-import is a no-op
and reuses the already-registered objects.
"""

from prometheus_client import Counter
from prometheus_client import Gauge
from prometheus_client import Histogram

from app.core import metrics_multiprocess

# Latency buckets. The 120/300/600 tail exists because uploads/long requests can
# run for minutes — without those buckets p99 saturates at +Inf and hides real
# tail latency.
_HTTP_DURATION_BUCKETS = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
    30.0,
    60.0,
    120.0,
    300.0,
    600.0,
)

# DB query duration: 1ms → 10s. No statement/table labels (cardinality).
_DB_DURATION_BUCKETS = (
    0.001,
    0.0025,
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
)

# The duplicate-call detector: how many DB statements ran per HTTP request.
_DB_QUERIES_PER_REQUEST_BUCKETS = (0, 1, 2, 5, 10, 25, 50, 100, 250)


# Search-ready latency: seconds to minutes normally, hours when the indexer is backed up.
_SEARCH_READY_BUCKETS = (0.5, 1, 2, 5, 10, 30, 60, 120, 300, 600, 1800, 3600, 21600)

# One embedding request: a CPU batch can take seconds.
_EMBEDDING_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0)

_COLLECTORS_REGISTERED = False

# Declared here so module-level names exist for type checkers; populated by
# ``_register()`` exactly once on first import.
http_request_duration_seconds: Histogram
http_requests_total: Counter
http_requests_in_flight: Gauge
db_query_duration_seconds: Histogram
db_queries_per_request: Histogram
db_connection_hold_seconds: Histogram
db_pool_capacity: Gauge
db_pool_checked_out: Gauge
db_pool_overflow: Gauge
cache_operations_total: Counter
security_state_degraded_total: Counter
celery_queue_depth: Gauge
celery_tasks_published_total: Counter
celery_publish_refused_total: Counter
celery_queue_reserved: Gauge
celery_queue_orphaned: Gauge
celery_queue_oldest_unacked_age_seconds: Gauge
celery_queue_oldest_message_age_seconds: Gauge
transcription_runs_without_lease: Gauge
transcription_files_infra_requeued: Gauge
user_signups_total: Counter
service_token_requests_total: Counter
files_uploaded_total: Counter
backup_runs_total: Counter
backup_last_success_timestamp_seconds: Gauge
backup_last_status: Gauge
backup_stale_after_seconds: Gauge
media_mirror_runs_total: Counter
media_mirror_last_success_timestamp_seconds: Gauge
media_mirror_last_status: Gauge
media_mirror_last_run_objects: Gauge
search_indexing_failures_total: Counter
search_indexing_retries_total: Counter
search_indexing_files_awaiting_reindex: Gauge
task_rows_superseded_total: Counter
task_rows_superseded_active: Gauge
audit_outbox_stuck_events: Gauge
audit_spool_total: Counter
search_ready_latency_seconds: Histogram
search_embedding_request_seconds: Histogram
search_embedding_errors_total: Counter
search_semantic_fallback_total: Counter
search_semantic_highlight_skipped_total: Counter
redaction_llm_detector_skipped_total: Counter
search_query_vector_cache_total: Counter
search_embedding_parity_ok: Gauge
search_embedding_parity_min_cosine: Gauge
search_embedding_space_mismatch: Gauge
ot_dispatch_engines: Gauge
ot_fleet_free_live_slots: Gauge
ot_dispatch_backlog_audio_seconds: Gauge
ot_dispatch_queued_jobs: Gauge
ot_dispatch_latency_seconds: Histogram


def _register() -> None:
    """Build collectors on the default REGISTRY exactly once (re-import safe)."""
    global _COLLECTORS_REGISTERED
    global http_request_duration_seconds
    global http_requests_total
    global http_requests_in_flight
    global db_query_duration_seconds
    global db_queries_per_request
    global db_connection_hold_seconds
    global db_pool_capacity
    global db_pool_checked_out
    global db_pool_overflow
    global cache_operations_total
    global security_state_degraded_total
    global celery_queue_depth
    global celery_tasks_published_total
    global celery_publish_refused_total
    global celery_queue_reserved
    global celery_queue_orphaned
    global celery_queue_oldest_unacked_age_seconds
    global celery_queue_oldest_message_age_seconds
    global transcription_runs_without_lease
    global transcription_files_infra_requeued
    global user_signups_total
    global service_token_requests_total
    global files_uploaded_total
    global backup_runs_total
    global backup_last_success_timestamp_seconds
    global backup_last_status
    global backup_stale_after_seconds
    global media_mirror_runs_total
    global media_mirror_last_success_timestamp_seconds
    global media_mirror_last_status
    global media_mirror_last_run_objects
    global search_indexing_failures_total
    global search_indexing_retries_total
    global task_rows_superseded_total
    global task_rows_superseded_active
    global audit_outbox_stuck_events
    global audit_spool_total
    global search_indexing_files_awaiting_reindex
    global search_ready_latency_seconds
    global search_embedding_request_seconds
    global search_embedding_errors_total
    global search_semantic_fallback_total
    global search_semantic_highlight_skipped_total
    global redaction_llm_detector_skipped_total
    global search_query_vector_cache_total
    global search_embedding_parity_ok
    global search_embedding_parity_min_cosine
    global search_embedding_space_mismatch
    global ot_dispatch_engines
    global ot_fleet_free_live_slots
    global ot_dispatch_backlog_audio_seconds
    global ot_dispatch_queued_jobs
    global ot_dispatch_latency_seconds

    if _COLLECTORS_REGISTERED:
        return

    http_request_duration_seconds = Histogram(
        "http_request_duration_seconds",
        "HTTP request latency in seconds.",
        ["method", "route", "status"],
        buckets=_HTTP_DURATION_BUCKETS,
    )
    http_requests_total = Counter(
        "http_requests_total",
        "Total HTTP requests (5xx error rate derived in Grafana).",
        ["method", "route", "status"],
    )
    http_requests_in_flight = Gauge(
        "http_requests_in_flight",
        "HTTP requests currently being processed.",
        multiprocess_mode="livesum",
    )
    db_query_duration_seconds = Histogram(
        "db_query_duration_seconds",
        "Individual SQL statement execution time in seconds.",
        buckets=_DB_DURATION_BUCKETS,
    )
    db_queries_per_request = Histogram(
        "db_queries_per_request",
        "Number of SQL statements executed during one HTTP request "
        "(the duplicate/N+1 query detector).",
        ["method", "route"],
        buckets=_DB_QUERIES_PER_REQUEST_BUCKETS,
    )
    db_connection_hold_seconds = Histogram(
        "db_connection_hold_seconds",
        "Seconds one HTTP request held pooled database connections (checkout to checkin, "
        "summed over the request), by route template. Requests that never touched the "
        "database are not observed.",
        ["route"],
        buckets=_HTTP_DURATION_BUCKETS,
    )
    # Pool gauges are plain Gauges driven by pool events (db_metrics.register_pool_metrics),
    # not a custom collector: multiprocess mode does not support custom collectors. livesum
    # adds up the live API processes, so the page shows the whole deployment's pool.
    db_pool_capacity = Gauge(
        "db_pool_capacity",
        "Connections the API's database pools may hold (pool_size + max_overflow, summed "
        "over live API processes).",
        multiprocess_mode="livesum",
    )
    db_pool_checked_out = Gauge(
        "db_pool_checked_out",
        "Pooled database connections currently in use by the API (summed over live API processes).",
        multiprocess_mode="livesum",
    )
    db_pool_overflow = Gauge(
        "db_pool_overflow",
        "Connections open beyond pool_size (negative while a pool is still filling), "
        "summed over live API processes.",
        multiprocess_mode="livesum",
    )
    cache_operations_total = Counter(
        "cache_operations_total",
        "Cache lookups by backend and result.",
        ["cache", "result"],
    )
    security_state_degraded_total = Counter(
        "security_state_degraded_total",
        "Times a security control could not reach its shared state store (Redis, or the "
        "database for auth configuration) and fell back. ALERT ON THIS: shared state is "
        "what makes revocation, lockout and MFA replay protection work across replicas, "
        "and auth_config is the admin-set authentication configuration. `control` is the "
        "control affected; `fallback` is what was used instead (database = authoritative, "
        "deny = failed closed, local = per-process approximation, env = the .env value).",
        ["control", "fallback"],
    )
    celery_queue_depth = Gauge(
        "celery_queue_depth",
        "Pending tasks per Celery queue (priority sub-lists summed).",
        ["queue"],
        multiprocess_mode="mostrecent",
    )
    # Incremented by the ``before_task_publish`` receiver in ``app/core/celery.py`` (issue
    # #898), so each process counts what IT published: on the API process, that is work a
    # request started. ``app.core.inert`` reads it to prove a route crawl published nothing.
    celery_tasks_published_total = Counter(
        "celery_tasks_published_total",
        "Celery task messages published by this process, by task name. On the API process "
        "this is background work started by requests. task='"
        "opentranscribe.inert.probe' is the inertness checker's self-test, not real work.",
        ["task"],
    )
    # Label-less on purpose: a labelled prometheus_client counter exports no series until
    # ``labels()`` is first called, so an alert or a proof reads "absent" instead of 0. The
    # refusal path never reaches ``before_task_publish``, so it is counted here, not above.
    celery_publish_refused_total = Counter(
        "celery_publish_refused_total",
        "Celery publishes refused because DEMO_MODE is on (issue #628).",
    )
    celery_queue_reserved = Gauge(
        "celery_queue_reserved",
        "Tasks delivered to a worker and not yet acknowledged, per Celery queue "
        "(prefetched, plus RUNNING acks_late tasks). Autoscale on "
        "celery_queue_depth + celery_queue_reserved: depth alone trends to zero "
        "as the fleet saturates. Excludes orphans (see celery_queue_orphaned).",
        ["queue"],
        multiprocess_mode="mostrecent",
    )
    celery_queue_orphaned = Gauge(
        "celery_queue_orphaned",
        "Transcription-stage messages still unacknowledged although their run holds no "
        "lease: a dead worker took them. The orphan reaper requeues them within about a "
        "minute, so a value that stays above zero means the reaper is not running. Alert "
        "on it; never scale on it.",
        ["queue"],
        multiprocess_mode="mostrecent",
    )
    celery_queue_oldest_unacked_age_seconds = Gauge(
        "celery_queue_oldest_unacked_age_seconds",
        "Age of the oldest unacknowledged message per queue (live or orphaned). Compare "
        "with the longest expected task duration.",
        ["queue"],
        multiprocess_mode="mostrecent",
    )
    celery_queue_oldest_message_age_seconds = Gauge(
        "celery_queue_oldest_message_age_seconds",
        "Seconds the oldest message still WAITING on each Celery queue has been there (from "
        "its publish stamp; 0 when the queue is empty or the message is unstamped). A "
        "redelivered message includes its failed attempt; producer clock skew shifts it.",
        ["queue"],
        multiprocess_mode="mostrecent",
    )
    transcription_runs_without_lease = Gauge(
        "transcription_runs_without_lease",
        "Transcriptions in a non-terminal state that are neither running (no live lease) "
        "nor waiting in the broker. Should be zero; recovery requeues them within minutes.",
        multiprocess_mode="mostrecent",
    )
    transcription_files_infra_requeued = Gauge(
        "transcription_files_infra_requeued",
        "Files whose run has been requeued by infrastructure recovery (dead worker) at "
        "least TRANSCRIPTION_INFRA_REQUEUE_ALERT_THRESHOLD times: candidates for a poison "
        "input that kills every worker it reaches.",
        multiprocess_mode="mostrecent",
    )
    user_signups_total = Counter(
        "user_signups_total",
        "User account creations by authentication method (API process only).",
        ["method"],
    )
    # Issue #1393. Closed label set (``SERVICE_TOKEN_OUTCOMES``), never a token label:
    # one series per token would be unbounded cardinality.
    service_token_requests_total = Counter(
        "service_token_requests_total",
        "Requests authenticated with a service token, by outcome (ok, invalid, expired, "
        "revoked, owner_inactive, rate_limited, scope_refused, route_refused, "
        "concurrency_limited).",
        ["outcome"],
    )
    files_uploaded_total = Counter(
        "files_uploaded_total",
        "Media files accepted for processing by source (API process only).",
        ["source"],
    )
    # Backup collectors run in a Celery worker, so their state is persisted to
    # SystemSettings by the run task and projected here at scrape time by
    # ``app.services.system.backup_metrics.update_backup_metrics`` — at most once per
    # ``JOB_METRICS_TTL_SECONDS``, not on every scrape (issue #1001).
    backup_runs_total = Counter(
        "backup_runs_total",
        "Scheduled/manual database backup runs by result (synced from the DB at scrape).",
        ["result"],
    )
    backup_last_success_timestamp_seconds = Gauge(
        "backup_last_success_timestamp_seconds",
        "Unix timestamp of the last successful database backup "
        "(0 = never; alert on time() - this > N).",
        multiprocess_mode="mostrecent",
    )
    backup_last_status = Gauge(
        "backup_last_status",
        "1 when the most recent backup run succeeded, 0 when it failed "
        "(0 also before any run — gate alerts on backup_runs_total > 0).",
        multiprocess_mode="mostrecent",
    )
    # Media mirror (issue #242) — same sample-at-scrape pattern as the backup
    # collectors above (state persisted to SystemSettings by the download-queue
    # worker, projected here by app.services.system.backup_metrics.update_media_mirror_metrics).
    backup_stale_after_seconds = Gauge(
        "backup_stale_after_seconds",
        "Age in seconds past which the last successful backup counts as stale: 1.5x the "
        "longest gap of backup.schedule; 0 when backups are disabled or the schedule is invalid.",
        multiprocess_mode="mostrecent",
    )
    media_mirror_runs_total = Counter(
        "media_mirror_runs_total",
        "Scheduled/manual media mirror runs by result (synced from the DB at scrape).",
        ["result"],
    )
    media_mirror_last_success_timestamp_seconds = Gauge(
        "media_mirror_last_success_timestamp_seconds",
        "Unix timestamp of the last successful media mirror run "
        "(0 = never; alert on time() - this > N).",
        multiprocess_mode="mostrecent",
    )
    media_mirror_last_status = Gauge(
        "media_mirror_last_status",
        "1 when the most recent media mirror run succeeded, 0 when it failed "
        "(0 also before any run — gate alerts on media_mirror_runs_total > 0).",
        multiprocess_mode="mostrecent",
    )
    media_mirror_last_run_objects = Gauge(
        "media_mirror_last_run_objects",
        "Object counts from the most recent media mirror run by outcome "
        "(copied/skipped/failed/excluded).",
        ["outcome"],
        multiprocess_mode="mostrecent",
    )

    # Search indexing (issue #1182). The two counters are incremented inside the indexing
    # task (served on the worker's WORKER_METRICS_PORT when enabled); the gauge is derived
    # from the database at scrape time (app.services.system.backup_metrics.update_search_indexing_metrics)
    # so it is correct on the API process, which is the one that is always scraped.
    search_indexing_failures_total = Counter(
        "search_indexing_failures_total",
        "Search indexing attempts that raised, by reason: retrying (another attempt is "
        "scheduled), exhausted (retry horizon spent; the sweep takes over), terminal "
        "(not retryable, e.g. the file was deleted), waiting (the embedder could not serve "
        "after its bounded retries; re-queued when the engine reports it ready).",
        ["reason"],
    )
    search_indexing_retries_total = Counter(
        "search_indexing_retries_total",
        "Search indexing retries scheduled after a failed attempt.",
    )
    search_indexing_files_awaiting_reindex = Gauge(
        "search_indexing_files_awaiting_reindex",
        "Completed files with a transcript that are not yet searchable: indexing failed, "
        "is waiting on a retry, or never ran. Alert if it stays above zero.",
        multiprocess_mode="mostrecent",
    )

    # Superseded task rows (issue #1185). The counter is incremented by the recovery sweep and
    # by task creation, both in Celery workers (served on the worker's WORKER_METRICS_PORT when
    # enabled); the gauge is derived from the database at scrape time from the SAME predicate the
    # sweep uses (app.services.jobs.task_row_supersede), so it is correct on the API process.
    task_rows_superseded_total = Counter(
        "task_rows_superseded_total",
        "Task rows marked failed with the reason 'superseded by <task id>' because a newer "
        "run of the same step for the same file replaced them, by task type.",
        ["task_type"],
    )
    task_rows_superseded_active = Gauge(
        "task_rows_superseded_active",
        "Active (pending/in_progress) task rows that a newer completed row of the same step "
        "for the same file has superseded: what the recovery sweep resolves on its next run. "
        "Should be zero; alert if it stays above zero for longer than a sweep interval.",
        multiprocess_mode="mostrecent",
    )

    # Governance audit outbox (v459, issue #1329). Derived from the database at scrape time
    # (app.services.audit.audit_outbox.refresh_stuck_gauge) with the predicate the relay logs by, so it
    # is correct on the API process.
    audit_outbox_stuck_events = Gauge(
        "audit_outbox_stuck_events",
        "Audit events committed to audit_outbox that the audit sink has not received "
        "within 15 minutes, or that it rejected. Should be zero; alert if it stays above zero.",
        multiprocess_mode="mostrecent",
    )

    audit_spool_total = Counter(
        "audit_spool_total",
        "Outcome audit events by how they were recorded: result=spooled (committed to the audit "
        "outbox, indexed in the background) or degraded (the outbox write failed, so the event "
        "was indexed on the request thread instead). A rising degraded count means PostgreSQL "
        "or the audit pool is unhealthy.",
        ["result"],
    )

    # Embedding and search-readiness (issue #1232). Observed inside Celery workers (indexing)
    # and the API (query embedding); served on the worker's WORKER_METRICS_PORT when enabled.
    # `provider` is the bounded set opensearch|remote; `kind` is document|query.
    search_ready_latency_seconds = Histogram(
        "search_ready_latency_seconds",
        "Seconds from a transcript being saved (media file completed_at) to its search "
        "indexing task succeeding: the time until the file is searchable.",
        buckets=_SEARCH_READY_BUCKETS,
    )
    search_embedding_request_seconds = Histogram(
        "search_embedding_request_seconds",
        "Seconds one embedding request took, by provider and kind (document|query).",
        ["provider", "kind"],
        buckets=_EMBEDDING_BUCKETS,
    )
    search_embedding_errors_total = Counter(
        "search_embedding_errors_total",
        "Embedding requests that failed, by provider and reason (timeout, overload, "
        "unreachable, bad_response, ...).",
        ["provider", "reason"],
    )
    search_semantic_fallback_total = Counter(
        "search_semantic_fallback_total",
        "Searches answered with BM25 only because the embedding provider failed, by reason.",
        ["reason"],
    )
    search_semantic_highlight_skipped_total = Counter(
        "search_semantic_highlight_skipped_total",
        "Result pages shown without semantic passage marks (a slower-than-budget or failed "
        "embedding provider), by reason.",
        ["reason"],
    )
    redaction_llm_detector_skipped_total = Counter(
        "redaction_llm_detector_skipped_total",
        "Redaction scans in which the opt-in LLM detector did not run, by reason. "
        "remote_provider: the owner's LLM is not local, and that detector sends raw "
        "transcript text, so it is local-only.",
        ["reason"],
    )
    search_query_vector_cache_total = Counter(
        "search_query_vector_cache_total",
        "Query-vector lookups of the per-process cache (pagination and chat legs reuse a "
        "query's vector), by result: hit or miss.",
        ["result"],
    )
    search_embedding_parity_ok = Gauge(
        "search_embedding_parity_ok",
        "1 when the last embedding parity check passed, 0 when it refused.",
        multiprocess_mode="mostrecent",
    )
    search_embedding_parity_min_cosine = Gauge(
        "search_embedding_parity_min_cosine",
        "Minimum cosine similarity seen in the last embedding parity check.",
        multiprocess_mode="mostrecent",
    )
    # `space` is a space_key: bounded by SEARCH_EMBEDDING_MAX_SPACES (default 3) live spaces.
    search_embedding_space_mismatch = Gauge(
        "search_embedding_space_mismatch",
        "1 when the model served for a vector space does not match its index fingerprint, "
        "so its semantic leg is off.",
        ["space"],
        multiprocess_mode="mostrecent",
    )
    # The engine fleet (engine_client/fleet_metrics.py), refreshed from the Redis registry at
    # scrape time when OT_ENGINE_FLEET is on; absent otherwise. `engine` is the host of an
    # engine's gRPC target, bounded by the fleet's size; `class` an admission class.
    ot_dispatch_engines = Gauge(
        "ot_dispatch_engines",
        "Engines in the fleet registry by state (ready, not_ready, draining).",
        ["state"],
        multiprocess_mode="mostrecent",
    )
    ot_fleet_free_live_slots = Gauge(
        "ot_fleet_free_live_slots",
        "Free live-session slots each registered engine reports.",
        ["engine"],
        multiprocess_mode="mostrecent",
    )
    ot_dispatch_backlog_audio_seconds = Gauge(
        "ot_dispatch_backlog_audio_seconds",
        "Audio-seconds admitted and not yet finished, summed over registered engines (the "
        "backlog-per-instance scaling signal: divide by ot_dispatch_engines{state='ready'}).",
        multiprocess_mode="mostrecent",
    )
    ot_dispatch_queued_jobs = Gauge(
        "ot_dispatch_queued_jobs",
        "Jobs queued inside the engines, summed over registered engines, by admission class.",
        ["class"],
        multiprocess_mode="mostrecent",
    )
    ot_dispatch_latency_seconds = Histogram(
        "ot_dispatch_latency_seconds",
        "Seconds the dispatcher took to choose an engine for one call (registry read included).",
        buckets=_DB_DURATION_BUCKETS,
    )

    _COLLECTORS_REGISTERED = True


def observe_embedding(provider: str, kind: str, seconds: float) -> None:
    """Record one embedding request's duration. ``kind``: document | query."""
    search_embedding_request_seconds.labels(provider=provider, kind=kind).observe(seconds)


def count_embedding_error(provider: str, reason: str) -> None:
    """Count a failed embedding request."""
    search_embedding_errors_total.labels(provider=provider, reason=reason).inc()


def count_semantic_fallback(reason: str) -> None:
    """Count a search answered BM25-only because the embedding provider failed."""
    search_semantic_fallback_total.labels(reason=reason).inc()


def count_semantic_highlight_skipped(reason: str) -> None:
    """Count a result page shown without semantic passage marks."""
    search_semantic_highlight_skipped_total.labels(reason=reason).inc()


def count_llm_detector_skipped(reason: str) -> None:
    """Count a redaction scan whose LLM detector was skipped (``reason``: remote_provider)."""
    redaction_llm_detector_skipped_total.labels(reason=reason).inc()


def count_query_vector_cache(hit: bool) -> None:
    """Count one query-vector cache lookup (``hit`` or ``miss``)."""
    search_query_vector_cache_total.labels(result="hit" if hit else "miss").inc()


def set_space_mismatch(space: str, mismatched: bool) -> None:
    """Publish whether one vector space's served model disagrees with its index."""
    search_embedding_space_mismatch.labels(space=space).set(1 if mismatched else 0)


def observe_dispatch_latency(seconds: float) -> None:
    """Record how long one engine choice took."""
    ot_dispatch_latency_seconds.observe(seconds)


def set_parity(ok: bool, min_cosine: float) -> None:
    """Publish the last embedding parity check result."""
    search_embedding_parity_ok.set(1 if ok else 0)
    search_embedding_parity_min_cosine.set(min_cosine)


_register()
metrics_multiprocess.install()
