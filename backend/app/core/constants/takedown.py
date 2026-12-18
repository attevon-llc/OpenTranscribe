"""Coded defaults and limits of takedown notices and media URL revocation."""

# Takedown storage calls (quarantine tags, cache-copy deletes) use their own bounded client:
# the shared one waits up to 5 minutes and retries 5 times, which inside a quarantine request
# turns one unreachable storage endpoint into a request that hangs for half an hour.
TAKEDOWN_STORAGE_TIMEOUT_SECONDS = 10.0
# Wall-clock budget for media_revocation.settle_file's re-read-and-reapply rounds.
TAKEDOWN_SETTLE_DEADLINE_SECONDS = 60.0
#: Organization takedown actions are rate limited per user (issue #1253). Every quarantine or
#: release bumps the deployment-wide retrieval-cache version, so one tenant's churn costs every
#: tenant their cache; a per-tenant version is a separate follow-up.
ORG_TAKEDOWN_RATE_LIMIT = "30/hour"
#: Recording notices and outcomes, notifying owners, and reading the notice list (issue #1254).
#: Shared per user across the uuid-bearing routes: the limiter's default bucket includes the
#: path, so a per-route limit would give every distinct uuid a fresh allowance.
TAKEDOWN_NOTICE_RATE_LIMIT = "120/hour"
#: The compliance export is the heaviest read here and returns other tenants' metadata.
TAKEDOWN_EXPORT_RATE_LIMIT = "10/hour"
#: Rows one export may return. A partial export says so (``X-Export-Truncated``).
TAKEDOWN_EXPORT_MAX_ROWS = 20000
#: The owner's own takedown history, read by the SPA on the settings page.
TAKEDOWN_OWNER_READ_RATE_LIMIT = "120/hour"
