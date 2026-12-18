"""Coded defaults and limits of the audit log: content-access events, outbox, spool, retention, exports."""

# Content-access audit (#1277, governance plan D-10): a view-class event for the same
# (event, actor, resource, surface) is written at most once per this window.
CONTENT_AUDIT_DEDUP_SECONDS = 900
#: ``SystemSettings`` key (super_admin toggle, default OFF) that, together with the
#: ``audit.content_access`` capability, switches on the view / media-access / export events.
AUDIT_CONTENT_ACCESS_SETTING_KEY = "audit.content_access.enabled"
AUDIT_CONTENT_ACCESS_DEFAULT = False
#: Rough cost of content auditing, shown in the admin help text (governance plan 3.4): an
#: event is ~0.8 KB; with de-dup an active user writes ~34 KB a day.
AUDIT_EVENT_BYTES_ESTIMATE = 800
AUDIT_ACTIVE_USER_BYTES_PER_DAY_ESTIMATE = 34_000
#: Rows one audit-log export may return, for the super-admin and the organization-admin export alike
#: (issue #1277). It is also OpenSearch's default ``max_result_window``, so a larger page would fail.
AUDIT_EXPORT_MAX_ROWS = 10000
#: An organization admin's audit export: it reads the whole tenant's history in one request.
ORG_AUDIT_EXPORT_RATE_LIMIT = "10/hour"

# Hard floor for AUDIT_LOG_RETENTION_DAYS (0 = keep forever is the only value below it that is
# accepted). Enforced at startup in config and again inside the audit_prune() SQL function.
AUDIT_RETENTION_FLOOR_DAYS = 365

# Audit outbox (v459, services/audit_outbox.py, issue #1329). A relay pass claims at
# most BATCH rows; a claim is a lease that lapses after LEASE seconds (a relay that died mid-pass
# releases its rows that way). A failed delivery is retried after BASE * 2^(attempts - 1)
# seconds, capped at MAX. A pending row older than STUCK_AFTER (or a rejected one) is "stuck":
# the relay logs it at ERROR and the audit_outbox_stuck_events gauge counts it. Sent rows are
# deleted after SENT_RETENTION_DAYS (the sink holds them).
AUDIT_OUTBOX_BATCH_SIZE = 100
AUDIT_OUTBOX_LEASE_SECONDS = 120
AUDIT_OUTBOX_RETRY_BASE_SECONDS = 30
AUDIT_OUTBOX_RETRY_MAX_SECONDS = 300
AUDIT_OUTBOX_STUCK_AFTER_SECONDS = 900
AUDIT_OUTBOX_SENT_RETENTION_DAYS = 7

# Outcome events (``audit_logger.log``) are written to the outbox on a small pool of their own
# (services/audit_spool.py; one per API process, counted by test_db_connection_budget), never
# the request's: a request thread holding a pooled connection
# must not wait for a second one from the same pool. The write is one INSERT, so both bounds are
# short; past either, ``log()`` falls back to indexing synchronously.
AUDIT_SPOOL_POOL_SIZE = 1
AUDIT_SPOOL_MAX_OVERFLOW = 1
AUDIT_SPOOL_TIMEOUT_SECONDS = 0.5
AUDIT_SPOOL_CONNECT_TIMEOUT_SECONDS = 2
AUDIT_SPOOL_STATEMENT_TIMEOUT_MS = 1000
# After a failed write the spool is skipped for this long, so a down database costs one
# connect attempt per window instead of one per event (the fallback is the 2 s index write).
AUDIT_SPOOL_BACKOFF_SECONDS = 5
AUDIT_SPOOL_SHUTDOWN_JOIN_SECONDS = 5
