# app/db — session factory + the startup migration runner

## Purpose

**Alembic is the sole schema authority.** `migrations.py:run_migrations()` runs in the one-shot migrate
step (`python -m app.startup.migrate`, the compose `migrate` service) and, where
`RUN_MIGRATIONS_ON_STARTUP=true` (default; the dev stack), in the backend lifespan (`app/main.py`).
Three cases: empty DB, `upgrade head`; existing *untracked* DB, detect version, `stamp`, then upgrade;
tracked DB, apply pending. `alembic upgrade head` by hand is **production-only** and skips the
post-upgrade work (concurrent index builds, role reconcile, idle timeout): prefer
`python -m app.startup.migrate`. Design: `docs/design/migrate_job_plan.md`. There is no SQL bootstrap
file (the legacy one was removed in v0.7.0; pre-Alembic v0.3.3 databases are still detected and stamped).

## Key files

- `migrations.py` — the runner plus `_detect_schema_version()` (`schema_detect.ladder.detect_version`).
- `schema_detect/` — one module per era with its probes and arms (`ARMS`, newest first); `ladder.py`
  concatenates them (`LADDER`), pinned by `test_schema_detection_ladder.py`. Probes never write SQL: they
  ask `catalog.py`'s `Catalog` (`has_column`, `has_index`, `has_row` for data-only revisions). Era-by-era
  detail: `backend/app/db/notes/schema-detect-eras.md`.
- `base.py` — `engine`, `SessionLocal`, `Base`, `get_db()`. `session_utils.py` — `session_scope()` (tasks),
  `session_or_own(db)`. One session per request (`tests/unit/db/test_request_paths_use_one_session.py`).
- `keyset.py` — the one keyset (seek) paging helper, never `OFFSET`. Post-upgrade indexes are declared in
  the `*_indexes.py` modules and built by `_retry_concurrent_indexes` through `concurrent_indexes.py`
  (AUTOCOMMIT, per-statement `lock_timeout`, INVALID leftover dropped first, never raises); each has a
  natural plan test.
- `audit_protection.py` — registry of audit-protected tables (see roles note). `roles.py`, `role_check.py`,
  `migration_connection.py` — owner vs runtime role.
- SQL layer and query-bounds rules (what may hold SQL outside `app/db`, `baselines/sql_layer.txt`):
  `docs-site/docs/developer-guide/testing.md`.

## Adding a schema change

1. New revision in `backend/alembic/versions/`, **idempotent SQL** (`IF NOT EXISTS`, `DO $$ ... END $$`).
2. Update the SQLAlchemy model in `app/models/`; the Pydantic schema in `app/schemas/` if exposed.
3. **Add a detection arm for the new version**: a marker column/table/constraint unique to the revision
   (created last), a probe in the newest era module of `schema_detect/` and an arm at the TOP of its `ARMS`
   (a new era module only when one outgrows its size cap). Add the step to `_MODERN_CHAIN` in
   `tests/unit/tooling/test_schema_detection_ladder.py`. Skipping this silently mis-stamps untracked DBs.
4. Test both paths: `./opentr.sh reset dev` (full chain) and a rebuild-and-restart (applied over an existing
   DB). A DDL consistency test takes `ddl_session` (a clone of a template this runner builds).
5. Revision-by-revision context and the three renumbering incidents (parallel branches that merged cleanly
   but forked the `down_revision` graph): `backend/app/db/notes/revision-history.md`. **Derive the head,
   never trust prose**: `scripts/release-tests/lib/alembic-head.py`.

## Rules

- **Two connection URLs** (#1352): `MIGRATION_DATABASE_URL` (owner: Alembic, runner, advisory lock) and
  `DATABASE_URL` (runtime); equal unless `POSTGRES_APP_USER` is set. Only migration engines
  (`create_migration_engine()`, `install_audit_maintenance_switch()` in `alembic/env.py`) set
  `opentranscribe.audit_maintenance = 'on'`; never add that to `base.py`. **Never use a libpq
  `options=-c ...` startup parameter** (RDS Proxy and PgBouncer refuse it; do not re-add `connect_args["options"]`).
- Under the role split only `migrate` holds owner credentials (`deploy/compose/docker-compose.db-roles.yml`);
  nothing in the API may connect as `POSTGRES_USER` (`tests/unit/auth/test_runtime_role_least_privilege.py`).
  **Never `DROP ROLE`.** Never widen an audit table's `mutable_columns` without a failing test that needs it;
  every `ON DELETE SET NULL` column must be in `nullable_on_cascade`.
- **Never hold a transaction across slow work** (#440): short read session, slow work, short write session.
  Gate: `scripts/guards/audit-session-lifetime.py`. ⚠️ A session opened a way `_SESSION_OPENERS` does not
  name is INVISIBLE to all nine detectors (a phased chat turn scored 0 findings because
  `session_factory()` was not recognised): add the name plus a must-fire and a must-stay-clean self-test case,
  then verify by mutation (delete the name, the self-test must break).
- **`DB_IDLE_IN_TRANSACTION_TIMEOUT_MS`** (default 5 min, 0 disables) is the server-side backstop (#1381):
  `ALTER ROLE ... SET` at startup plus a pool `connect` event. It cannot interrupt a slow query, only an idle one.
- **Overload is a 503**: pool timeout, `DB_STATEMENT_TIMEOUT_MS` (30 s coded default; long-running processes call `release_statement_timeout`, see notes/roles-and-idle-timeout.md) and `REQUEST_DEADLINE_SECONDS` answer 503 +
  `Retry-After`; a broad `except` around session use calls `core.db_overload.reraise_db_overload(exc)` first.
  Auth ends its read transaction (`end_read_transaction`) so a handler starts with no connection checked out.
  Detail for roles, backstop and lifecycle: `backend/app/db/notes/roles-and-idle-timeout.md`.
- **Add a new lifespan step to the startup table with its decision** (migrate step, elected once per boot via
  `utils/boot_once.run_once_per_boot`, dispatched to Celery, or per process):
  `backend/app/db/notes/startup-elections.md`, pinned by `tests/unit/startup/test_startup_elections.py`.

## Traps

- ⚠️ **A restore is not finished until you decide which image serves it.** Restarting the previously-running
  image over a database restored to an OLDER dump silently migrates the backup forward (#610). `restore_database`
  (`scripts/lib/common.sh`) holds the app stopped on an alembic head mismatch and prints the two next moves
  (`./opentranscribe.sh update --rollback` or `--migrate-forward`); decision function `pg_restore_restart_decision`
  (`backend/tests/unit/tooling/test_restore_restart_decision.py`). `run_migrations()` itself is unchanged.
- **The `pg_advisory_lock(42)` guard covers the migration; keep it that way** (#284 A1.4). The lock is
  session-scoped, so it is taken on a dedicated `lock_engine`/`lock_conn` held across `command.upgrade()` and
  unlocked on that same session. Do not move the acquire into a context manager or add an `unlock_engine`
  (`tests/unit/db/test_celery_reliability.py`). The wait is bounded by `MIGRATION_LOCK_TIMEOUT_S` (default 900 s).
- **Migrate step exit codes are a contract**: `0` ok, `1` failed, `3` lock timeout, `4` database unreachable within
  `DB_STARTUP_WAIT_S`. It lives in `app/startup/` because it seeds via `app.initial_data`, which `app.db` may not
  import (import-linter layers).
- Only the migrate step and the backend run migrations, never Celery workers. With `RUN_MIGRATIONS_ON_STARTUP=false`
  readiness fails 503 unless the schema is at head; every compose chain with `migrate` sets it false on the API
  except dev (`tests/unit/tooling/test_compose_migrate_service.py`). A lifespan migration failure is `SystemExit(1)`.
  Paths that skip `depends_on` (`compose start`, `up --no-deps`) do not run `migrate`:
  `scripts/lib/common.sh:compose_run_migrate` runs it explicitly.
- **The detection ladder legitimately names pre-`v380` spellings** (`schema_detect/legacy.py`,
  `schema_detect/auth_identity.py`); those modules and `core/legacy_auth_env.py` are exempt from the OIDC naming
  invariant.
- **A superseded revision's detection test compares chain position, not identity**: use
  `tests/unit/support/_migration_detection.assert_detected_at_or_after`, never `== REVISION`.
- `_repair_skipped_v230()` is a permanent post-hook after every migration; do not remove it.
- `Base` deliberately has **no `naming_convention`** (it would rename existing constraints).
- The runner widens `alembic_version.version_num` to `VARCHAR(128)` on every start (long descriptive revision ids).
- "relation does not exist" almost always means the stack was started with bare `docker compose`; relaunch with
  `./opentr.sh start dev`.

## Checks

`tests/unit/tooling/test_schema_detection_ladder.py`, `tests/unit/db/test_migration_lock_timeout.py`,
`tests/unit/startup/test_startup_elections.py`, `tests/unit/db/test_audit_protection_registry.py`,
`tests/integration/test_idle_in_transaction_backstop.py`, `scripts/guards/audit-session-lifetime.py`.
