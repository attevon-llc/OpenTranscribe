---
title: "Audit event delivery (outbox)"
description: "Audit event delivery (outbox)"
---

Part of [Audit record integrity](./audit-integrity.md).

## Governance audit outbox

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

Alerts on the two metrics are listed in [Monitoring](./monitoring.md).
