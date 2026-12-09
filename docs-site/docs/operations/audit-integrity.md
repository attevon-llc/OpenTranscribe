---
title: Audit record integrity
description: Stop the application from rewriting or deleting audit records in the database, and enforce it with a second database role
---

# Audit record integrity

Several database tables are the record of what happened: the authentication configuration
change log, the support-access use log and grants, the speaker identity history, the erasure ledger, the takedown notice
tables and the legal acceptance records. This page explains how the application is prevented
from rewriting or deleting them, what that does and does not cover, and how to turn on the
enforced mode.

## What is protected

| Table | The application may | Never pruned |
|---|---|---|
| `auth_config_audit` | insert; clear the actor when that user is deleted | no (see [Retention](#retention)) |
| `support_access_use` | insert | no (see [Retention](#retention)) |
| `support_access_grant` | insert; set the decision, validity window and revocation | yes |
| `erasure_ledger` | insert; update status, attempt and counter columns, the cancellation time and the index-check cursor | yes |
| `erasure_receipt` | insert | yes |
| `takedown_notice`, `takedown_notice_file`, `takedown_notification` | insert; update outcome and delivery columns | yes |
| `speaker_identity_event` | insert; delete only through a speaker's cascade or a voiceprint purge; clear the actor when that user is deleted | yes |
| `legal_acceptance` | insert; pseudonymise on account deletion; delete through its own retention sweep | own sweep |

Deleting a user or an organization still works: the foreign keys that point at them are
`ON DELETE SET NULL`, the audit row stays, and only the pointer is cleared. The row that
records who acted therefore survives the actor.

Two tables are deliberately **not** protected, each with its reason in
`backend/app/db/audit_protection.py`: the organization legal-hold tables (they belong to the
organization and are removed with it, and placement and release are already in the audit
stream) and `usage_event` (a table an edition may manage itself).

## What is NOT covered

- **The OpenSearch audit stream** (`audit-logs-YYYY.MM`) holds the main audit trail
  (authentication, administration, content and privacy events). This feature does not protect
  it. Its protection is the OpenSearch security plugin, which is off by default.
- **The audit fallback file** (`AUDIT_LOG_FALLBACK_PATH`) and the **erasure journal** are files
  owned by the application user and can be truncated by it. The standard output stream of the
  `audit` logger, collected by your container log driver or a SIEM, is the copy outside the
  application's reach.
- **Someone with the database owner password** (or shell access to the database host) can do
  anything. See [the two postures](#the-two-postures).

## Two layers

1. **Immutability trigger (always on).** A trigger on each protected table refuses `DELETE`,
   `TRUNCATE` and any `UPDATE` of a column outside the table's lifecycle columns. The refusal
   is SQLSTATE `42501` (`insufficient_privilege`) with a message naming the table. In a
   single-role installation this is an **accident guard**: it stops ORM bugs and stray
   scripts, but the table owner can still drop it.
2. **Application role (opt in).** A second database role, `POSTGRES_APP_USER`, is what the
   backend and workers connect as. It is not a superuser, owns nothing, and on the protected
   tables holds `SELECT`, `INSERT` and `UPDATE` on lifecycle columns only: no `DELETE`,
   `TRUNCATE`, `TRIGGER` or `REFERENCES`. This is the boundary: even with the trigger dropped,
   the role cannot change the data.

`POSTGRES_USER` stays the owner and migration role.

## Enable it

Set both values in `.env` and recreate the containers:

```bash
POSTGRES_APP_USER=ot_app
POSTGRES_APP_PASSWORD=<a long random value>
```

```bash
./opentranscribe.sh restart
```

Leave `DATABASE_URL` blank (it is built from the application credentials). If you manage the
connection strings yourself, set `MIGRATION_DATABASE_URL` to the owner and point `DATABASE_URL`
at the application role; setting `POSTGRES_APP_USER` together with an explicit `DATABASE_URL`
and no `MIGRATION_DATABASE_URL` is refused at startup.

On every start the one-shot `migrate` service migrates as the owner, creates or updates the role,
and re-applies its grants from one registry; the backend and workers then verify by measurement that the runtime role really cannot
rewrite audit rows. **If you asked for the split and it is not effective** (for example the
role turned out to be a superuser, or owns a protected table), the backend and the workers
refuse to start and log the reason.

The `docker-compose.db-roles.yml` overlay is loaded automatically when `POSTGRES_APP_USER` is
set. It removes the owner password from every service except the one-shot `migrate` service, so a worker that
runs ffmpeg or model code on untrusted media never holds it.

To disable, unset both values and recreate. Everything connects as the owner again; the
now-unused role is left in place and is never dropped by the application.

### Managed databases

If the role is created by your infrastructure tooling, set `POSTGRES_APP_ROLE_PROVISION=false`.
The grants are still applied on every start. The owner needs the right to grant privileges on
the tables; to create the role itself it also needs `CREATEROLE`.

## The two postures

With the shipped compose files, the role split is full separation. Only the one-shot
`migrate` service holds the owner credentials: it applies the migrations and re-applies the
application role's grants, then exits. The backend and every worker have the owner password
removed, connect with the application role only, and never migrate
(`RUN_MIGRATIONS_ON_STARTUP=false`, including the development stack). Code execution inside
any long-running process therefore cannot reach the owner password. Interactive password
sign-in connects with the application role as well.

On your own orchestrator, do the same: run the migrations as a separate job that holds the
owner credentials, and give the API only the application credentials with
`RUN_MIGRATIONS_ON_STARTUP=false`:

```bash
python -m app.startup.migrate     # migrations, then the grants (python -m app.db.roles reconcile)
```

The grants are re-applied by every run of the migrate step, which covers each upgrade. After a
database restore, run the migrate step (or `python -m app.db.roles reconcile`) again.

## Verify

**Settings > Audit Logs** shows an *Audit record protection* row: **Enforced**, or **Not
enforced** with the note that the guard is an accident guard only. It is read from the
database (`has_table_privilege`), not from the configuration. The same measurement is
available to a super administrator at `GET /api/admin/security/audit-integrity`.

## Errors you may see

| Message | Meaning |
|---|---|
| `audit records in <table> are append-only: DELETE refused` | Something tried to delete an audit row. Delete audit data only through the documented retention sweep. |
| `audit records in <table> are append-only: UPDATE of a protected column refused` | Something tried to change a recorded value. Lifecycle columns (status, outcome, revocation) remain updatable. |
| `database role split was requested ... but is not effective` | The application role can still rewrite audit rows. The message lists why. |

A data migration that must repair an audit row runs under a maintenance setting that the
migration runner applies and that only the table owner can use.

## Restores

A backup is taken with `--no-acl`, so a restored database has no grants for the application
role. The next run of the `migrate` service (every start of the shipped stack) re-applies them (or run `python -m app.db.roles reconcile`
in a migrate-job deployment). The immutability triggers are part of the dump and come back
with it.

## Retention

`AUDIT_LOG_RETENTION_DAYS` controls how long rows are kept in the prunable Postgres audit
tables (`auth_config_audit` and `support_access_use`):

- `0` (the default) keeps them forever.
- Any other value must be **365 or more**; a smaller value is refused at startup.
- A daily sweep deletes rows older than the value through a database function that refuses
  every other table and enforces the 365-day floor itself, so a wrong value can never delete a
  younger row.
- The same sweep deletes the **OpenSearch audit indices** (`audit-logs-YYYY.MM`, one per month)
  whose month ended more than the value ago, so the searchable audit trail follows the same
  retention. A month's index is judged by the END of the month, so it is never deleted while any of
  its events is younger than the retention. Each index is deleted by its exact name (the name must
  match `audit-logs-YYYY.MM`; nothing else is ever touched, and no wildcard is used in a delete). The
  365-day floor is enforced again in this code. An index that cannot be deleted, or a cluster that
  cannot be reached, is reported in the task result and the log and retried the next day; it never
  stops the Postgres pruning. With `AUDIT_LOG_TO_OPENSEARCH` off there is nothing to prune. The
  events written to the local fallback file are not pruned by the application: rotate that file with
  your log tooling.

The erasure ledger, takedown records and support-access grants are evidence and are never
pruned. Legal acceptance records have their own retention (see
[Legal documents](../legal/legal-documents.md)).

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

## Upgrade and rollback

- **Upgrading** adds the triggers and changes nothing else; the role split stays off until you
  enable it. If a code path legitimately changes a protected row in a way the application does
  not expect, it now fails loudly with the error above instead of silently succeeding.
- **Rolling back** to a release without this feature: restore the pre-upgrade backup, or run
  `alembic downgrade` by one revision (it drops the triggers and functions, no data is lost).
  Unset `POSTGRES_APP_USER` first; older releases ignore the setting and connect as the owner.
