# backend/tests — the DDL isolation lock (`ddl_exclusive`)

Moved intact from `backend/tests/CLAUDE.md`.

## DDL tests run in a clone; the lock remains for the rest

A test whose DDL and assertions use only the connection it is handed takes `ddl_session` (or
`ddl_engine`; `ddl_normal_user` / `ddl_admin_user` are the user fixtures there) and carries **no**
`ddl_exclusive`. `fixtures/db_template.py` gives each module, per xdist worker, its own database:

- **Template** `ot_tpl_<key16>`, keyed on `alembic/versions/**`, `alembic/env.py`, `app/db/**/*.py` (the `schema_detect/`
  subpackage included), `app/startup/migrate.py`, the fixture file, every `app` module outside
  `app/db` that a revision imports (one level deep: import a constant from where it is defined),
  the server version and the extension versions. A catalog fingerprint was weighed and not used:
  it can only be read after a build, and the key must decide before one. Built
  once per key by `python -m app.startup.migrate --no-seed` (so it has the post-upgrade concurrent
  indexes and the role reconcile that bare `alembic upgrade head` skips), under a session advisory
  lock in the `postgres` database, then frozen `IS_TEMPLATE true ALLOW_CONNECTIONS false`. Templates
  of other keys are dropped after 7 days. A key change costs one rebuild, on the first run after it.
- **Clone** `ot_t_<worker>_<pid>_<n>_<hex8>`: `CREATE DATABASE ... TEMPLATE ... STRATEGY WAL_LOG`
  (`FILE_COPY` when the template is over 128 MB, i.e. a seeded plan world: `copy_strategy`)
  when the module's first clone test starts, dropped `WITH (FORCE)` in a `finally` after its last.
  Its `COMMENT` records when it was made; `./opentr.sh test-cleanup` sweeps one a killed worker left
  once it is an hour old and idle (Tier A, `scripts/lib/test_artifact_sweep.py`).
  A `FILE_COPY` clone first takes one of `LARGE_CLONE_SLOTS` (8) session advisory locks in the `postgres`
  database and keeps it until the drop, so at most 8 copies of the 392 MB seeded world exist at once
  whatever the worker count (run 4, D-027: 16+ workers each held one and the stack's 4 GB Postgres
  tmpfs filled, 126 setup errors "No space left on device"; the fresh stack's `postgres_data` is now 12g,
  pinned by `test_release_test_fresh_stack.py`). A failed `CREATE DATABASE` carries a note naming
  the live clones and their sizes.
- **No lock.** An advisory lock is local to its database (PostgreSQL 17, `pg_locks`), and DDL in the
  clone locks nothing in the shared database, so the clone's engines are exempt from the connection
  hook below (`db_locks.register_private_engine`).
- **Needs CREATE DATABASE.** The role in `MIGRATION_DATABASE_URL` must be superuser or `CREATEDB`
  (true for the dev, `--fresh`, throwaway and CI servers); otherwise `ddl_template` fails with the
  `ALTER ROLE ... CREATEDB` fix line, never a skip.

`unit/db/test_ddl_marker_discipline.py` sees class-level markers (decorator or `pytestmark`) and
autouse fixtures, module or class level, that run DDL, as well as the module-level kinds.
It checks a fourth direction: DDL on `ddl_session`/`ddl_engine`
with the marker fails (`test_ddl_in_a_clone_does_not_carry_the_marker`). The marker below is for
what cannot move: a test reaching app code that opens `SessionLocal()`, `session_scope()` or the
global `engine` on the shared database.

## The lock (`ddl_exclusive`)

**DDL tests need more than `xdist_group`, and the marker goes on the TEST, never the module.**
`DROP TABLE`/`ALTER TABLE ... DROP CONSTRAINT` takes `ACCESS EXCLUSIVE`, and when the dropped
object is a foreign key Postgres needs that lock on the *referenced* table too (removing the
FK's enforcement trigger, which lives there) — dropping `scim_token` also locks `user`, and
`v377`/`v381` `ALTER TABLE "user"` directly. Since nearly every other test touches a `user`
row, that can deadlock against any worker (issue #389). `xdist_group` cannot fix it: sharing a
worker only stops DDL tests colliding with *each other*. `@pytest.mark.ddl_exclusive` makes
`db_session` take a Postgres advisory lock (`tests/fixtures/db_locks.py`) — SHARED for every ordinary
test, EXCLUSIVE for a `ddl_exclusive` test — which is real cross-worker mutual exclusion.
**Every EXCLUSIVE acquisition is a stop-the-world barrier**: it drains all other workers and
queues every new one behind it. Applying the marker at module scope therefore turns each
read-only schema assertion in the module into a full-suite barrier — that is how the
`migration_ddl` group came to be 414 s of a 511 s wall clock with 111 tests marked and ~12
actually running DDL (issue #431). `unit/db/test_ddl_marker_discipline.py` enforces both
directions by AST: DDL without the marker fails, and the marker without DDL fails. It
discriminates *executed* DDL from DDL merely mentioned in a string, because three suites
assert on a migration's own source text and one passes `"'; DROP TABLE media_file; --"` as an
injection payload. `CREATE TEMP TABLE` is exempt (session-private `pg_temp_*` schema).
A test that opens its **own** connection cannot be reached by the marker: DDL on a private
database it created (`scratch_connection`, a module's `_scratch_database()`, or a helper wrapping
one) takes no lock at all and the guard recognises it, and any other own-connection DDL must call
`tests/fixtures/db_locks.py`'s `acquire_ddl_lock_exclusive()` itself. `unit/tooling/test_uuid7_migration_guard.py`
runs its raw v368 block on `ddl_engine`.
**App-opened connections are covered too.** `pytest_configure` installs
`db_locks.install_connection_lock_hook()`: class-level SQLAlchemy `ConnectionEvents` on
`Engine`, so every connection the process opens (`SessionLocal()`, Core connections, the
audit-spool/probe engines, eager Celery) takes the SHARED lock at its first statement. A
`ddl_exclusive` test's drain therefore waits for them; before this,
`test_v386_migration_consistency::test_detection_stamps_lower_without_the_table` deadlocked
against another worker's app session. While the process already holds the lock, in either
mode, the hook takes nothing: EXCLUSIVE means this is the DDL test, and a wait on its own
lock is a cycle Postgres cannot detect; SHARED means the test's own hold already keeps any
EXCLUSIVE from being granted. (A first version asked for a non-blocking SHARED lock there
too, and its test failed whenever another worker's DDL test was queued.) A test without
`db_session` gets one hold for its whole life (the `_DdlLockTestScope` plugin in `conftest.py`
opens the scope at setup and releases it after the last fixture teardown): the first
connection to reach Postgres opens a holder transaction and later connections take nothing.
Locking each connection instead let a new connection's first statement wait out another
worker's drain between two steps a race test was timing, which failed
`test_trash_restore_purge_race` (the restore ran after `purge_after` had passed). Not covered: raw DBAPI
connections, and a transaction that began under this process's hold and outlives it.
Pinned by `unit/db/test_app_connection_ddl_lock.py`.
Measured 2026-09-05, at ~12,900 tests total: the barrier now costs **6-13 s of a ~154 s
suite**, across 43 `ddl_exclusive` tests with ~4 s of actual DDL work — the rest is lock
queueing, not execution. **A two-pass split (running `ddl_exclusive` tests in a separate
pytest process) was measured and rejected**: the second process re-pays interpreter startup,
import, and collection, costing +20.3 s to +48.6 s to remove a barrier worth at most 12.9 s —
a net loss. Don't re-propose it without new evidence the collection cost can be shared.

## What still carries the marker (DB-T2)

One test: `unit/db/test_app_connection_ddl_lock.py::test_app_code_in_a_ddl_exclusive_test_does_not_wait_on_its_own_lock`.
It tests the lock itself: it takes the EXCLUSIVE lock on `db_session`, then opens `SessionLocal()`
(the global engine, on the shared database) and asserts that session does not wait on it. A clone
cannot stand in, because the lock and the app engine are the shared database's. Everything else
moved to `ddl_session`/`ddl_engine` (module clone) or to a private scratch database that takes no
lock. The one explicit `acquire_ddl_lock_exclusive` left is `integration/test_schema_catalog_postgres.py`,
whose `conn` is in a throwaway server's own database (the integration phase has no xdist drain).
