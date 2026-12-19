# Roles, session lifetime backstop, request connection lifecycle

Moved from `backend/app/db/CLAUDE.md`.

## Roles: migration URL vs runtime URL (issue #1352)

- **Two connection URLs.** `settings.MIGRATION_DATABASE_URL` (the owner; Alembic, the runner, the
  advisory lock, `app/db/migration_connection.py`) and `settings.DATABASE_URL` (runtime, `base.py`).
  They are equal unless `POSTGRES_APP_USER` is set. `alembic/env.py` takes its URL from
  `migration_database_url()`: it used to hand-build one from `POSTGRES_*` and ignored `DATABASE_URL`
  and the SSL mode. Migration engines (and only those) are built by `create_migration_engine()`
  (or `install_audit_maintenance_switch()` in `env.py`), which runs a session-level
  `SET opentranscribe.audit_maintenance = 'on'` from a pool `connect` event; never add that to
  `base.py`. Never go back to a libpq `options=-c ...` startup parameter: proxies/poolers such as
  RDS Proxy refuse connections that carry one.
- **Registry = one source of truth**: `audit_protection.py` (`PROTECTED_TABLES`, `EXEMPT_TABLES`,
  `register_protected_table` for editions). The v453 revision holds a frozen copy that
  `test_audit_protection_registry.py` compares with it. Never widen `mutable_columns` without a
  failing test that needs the column; every `ON DELETE SET NULL` column must be in
  `nullable_on_cascade` or deleting its parent fails.
- **Only the migrate step holds owner credentials under the split.** `deploy/compose/docker-compose.db-roles.yml`
  blanks `POSTGRES_PASSWORD` / `MIGRATION_DATABASE_URL` on `backend` and every worker and sets
  the API's `RUN_MIGRATIONS_ON_STARTUP=false` (dev too); `migrate` keeps them. Nothing in the
  API may connect as `POSTGRES_USER`: the password login (`auth/direct_auth.get_db_connection`)
  did, with its own psycopg2 connection, until it moved to `engine.raw_connection()`.
  Pinned by `tests/unit/auth/test_runtime_role_least_privilege.py`. The runtime-role check
  (`role_check.enforce_runtime_role`) is unchanged: it measures the connected role on the
  server and already refuses an owner/superuser runtime role when the split is requested.
- **Reconcile** (`roles.py`) runs at the end of `run_migrations()` and as
  `python -m app.db.roles reconcile`, as the owner, idempotently; it repairs a `--no-acl` restore.
  **Never `DROP ROLE`.** `role_check.py` measures the runtime role (`has_table_privilege`) for the boot
  check (backend lifespan and the Celery `worker_init`; requested-but-ineffective = exit 1) and the
  status endpoint.
- Postgres runs `ON DELETE SET NULL` as the OWNER of the referencing table, so revoking UPDATE from the
  app role does not break user or organization deletion. A BEFORE trigger still fires on that update,
  which is why the guard allows "declared columns go to NULL".

## Never hold a transaction across slow work (issue #440)

Open the session, do the database work, close it — then do the HTTP call / model inference /
file I/O. A session left open while the process does something else holds `ACCESS SHARE` on
every table it touched (which queues any `ALTER TABLE` behind it, including a migration) and
pins the VACUUM horizon for the whole cluster. 35 leaks of this shape were found and fixed;
one had a `celery-cpu-worker` connection `idle in transaction` for **48+ minutes**.

Two things keep it from coming back, and neither replaces the other:

- **`scripts/guards/audit-session-lifetime.py`** — 9 AST detectors, wired into `.pre-commit-config.yaml`
  (self-test first) and its own phase in `run-integration-tests.sh`. Allowlist entries need a
  written reason and a **stale entry fails the run**, so an exemption cannot outlive its subject.
  ⚠️ **A session opened any way `_SESSION_OPENERS` does not name is INVISIBLE to all nine
  detectors** — not under-reported, unreachable. When the chat turn was phased (`e486f948`)
  `answer_aggregation` began taking a `session_factory` instead of a `Session`, and neither
  `with session_factory() as db:` nor its `_short_session` wrapper was recognised, so that
  subsystem scored 0 findings because nothing could fire in it. Both names are in the set now.
  Adding a new way to open a session means adding its name here **and** a must-fire plus a
  must-stay-clean self-test case — then verifying by MUTATION: delete the name and the
  self-test must break. Reading the code is not verification; a name that matches nothing
  looks exactly like a clean subsystem.
- **`DB_IDLE_IN_TRANSACTION_TIMEOUT_MS`** (default 5 min, 0 disables) — the server-side backstop
  (#1381). Two layers, both on EVERY install (single-role included): (1) startup runs
  `roles.apply_idle_timeout_to_role` -> `ALTER ROLE <app role> SET idle_in_transaction_session_timeout`
  (`RESET` when 0), inside a savepoint so a host that forbids it only logs a warning; (2) the shared
  engine in `base.py` runs the same `SET` from a pool `connect` event
  (`migration_connection.install_idle_in_transaction_timeout`, the same helper pattern as the
  audit-maintenance switch), which is the fallback and also covers a role setting that lags. It is
  deliberately NOT a libpq `options=-c` startup parameter: RDS Proxy and PgBouncer reject those.
  The timeout **cannot interrupt a slow query, only an idle one**. The migration engines are
  separate and unaffected. Do not re-add `connect_args["options"]`.

`tests/integration/test_idle_in_transaction_backstop.py` proves it against a live server with
controls (same idle duration, no GUC -> survives; `pg_sleep` inside a statement is not killed), that
an app-engine session `SHOW`s the configured value on a default install, and that `ALTER ROLE`
storage is set and reset. `tests/unit/db/test_idle_in_transaction_backstop.py` asserts no startup
`options` and the connect listener.

## Request connection lifecycle (the scale foundations design notes)

1. **Auth ends its transaction.** `get_current_user` / `get_current_active_user` /
   `get_optional_current_user` call `session_utils.end_read_transaction(db, user)` (expunge,
   commit, re-add), so a handler starts with **no** connection checked out. Measure it with the
   pool (`checkedout()`), not `Session.in_transaction()`: the re-`add()` autobegins an ORM
   transaction that holds no connection.
2. **Never hold a transaction across non-DB I/O** (the section above).
3. **Overload is a 503.** Pool timeout, `DB_STATEMENT_TIMEOUT_MS` (30 s coded default, compose does not restate it; Celery workers and beat (`core/celery_worker_lifecycle.py`) and the `app.scripts` CLIs (`app/scripts/__init__.py`) call `migration_connection.release_statement_timeout(engine)`, the migration engine never installs it, and one long API route uses `SET LOCAL statement_timeout` in its own transaction) and
   `REQUEST_DEADLINE_SECONDS` (`request_deadline.py`) answer 503 + `Retry-After`, one log line
   (`api/overload_response.py`). A broad `except` around session use calls
   `core.db_overload.reraise_db_overload(exc)` first; `test_overload_classes_not_swallowed.py`.
