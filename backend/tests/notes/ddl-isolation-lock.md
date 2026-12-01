# backend/tests — the DDL isolation lock (`ddl_exclusive`)

Moved intact from `backend/tests/CLAUDE.md`.

**DDL tests need more than `xdist_group`, and the marker goes on the TEST, never the module.**
`DROP TABLE`/`ALTER TABLE ... DROP CONSTRAINT` takes `ACCESS EXCLUSIVE`, and when the dropped
object is a foreign key Postgres needs that lock on the *referenced* table too (removing the
FK's enforcement trigger, which lives there) — dropping `scim_token` also locks `user`, and
`v377`/`v381` `ALTER TABLE "user"` directly. Since nearly every other test touches a `user`
row, that can deadlock against any worker (issue #389). `xdist_group` cannot fix it: sharing a
worker only stops DDL tests colliding with *each other*. `@pytest.mark.ddl_exclusive` makes
`db_session` take a Postgres advisory lock (`tests/db_locks.py`) — SHARED for every ordinary
test, EXCLUSIVE for a `ddl_exclusive` test — which is real cross-worker mutual exclusion.
**Every EXCLUSIVE acquisition is a stop-the-world barrier**: it drains all other workers and
queues every new one behind it. Applying the marker at module scope therefore turns each
read-only schema assertion in the module into a full-suite barrier — that is how the
`migration_ddl` group came to be 414 s of a 511 s wall clock with 111 tests marked and ~12
actually running DDL (issue #431). `unit/test_ddl_marker_discipline.py` enforces both
directions by AST: DDL without the marker fails, and the marker without DDL fails. It
discriminates *executed* DDL from DDL merely mentioned in a string, because three suites
assert on a migration's own source text and one passes `"'; DROP TABLE media_file; --"` as an
injection payload. `CREATE TEMP TABLE` is exempt (session-private `pg_temp_*` schema).
A test that opens its **own** connection cannot be reached by the marker — it must call
`tests/db_locks.py`'s `acquire_ddl_lock_exclusive[_raw]()` itself, as
`unit/test_uuid7_migration_guard.py` does for the raw v368 guard block.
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
Pinned by `unit/test_app_connection_ddl_lock.py`.
Measured 2026-09-05, at ~12,900 tests total: the barrier now costs **6-13 s of a ~154 s
suite**, across 43 `ddl_exclusive` tests with ~4 s of actual DDL work — the rest is lock
queueing, not execution. **A two-pass split (running `ddl_exclusive` tests in a separate
pytest process) was measured and rejected**: the second process re-pays interpreter startup,
import, and collection, costing +20.3 s to +48.6 s to remove a barrier worth at most 12.9 s —
a net loss. Don't re-propose it without new evidence the collection cost can be shared.
