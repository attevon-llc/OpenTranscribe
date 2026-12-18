---
title: Scale and query performance testing
description: Find slow database queries at scale on an isolated seeded stack, prove a fix with before and after numbers, and lock it in with regression tests.
---

How to find out whether a database query is slow at scale, prove a fix made it faster, and keep it
fast. Everything here runs on a local, isolated `--fresh` stack seeded with synthetic data; it never
touches the shared dev stack or real data.

The tools live in
`scripts/bench/perf/query-review/`, `scripts/bench/seed-query-review.sh`, `backend/app/scripts/scale_dataset/`
and `backend/tests/fixtures/query_budget.py`.

## The method, in order

1. **Measure first.** Seed a large synthetic dataset, drive the real endpoints, rank the
   statements, then replay the top ones under `EXPLAIN (ANALYZE, BUFFERS)`. A hypothesis only counts
   once a measurement confirms it; a guessed index is not a fix.
2. **Fix one thing.** A query rewrite, a loader change, or (only when the plan shows a scan the
   rewrite cannot remove) an index.
3. **Measure again** on the same snapshot with the same settings, and compare.
4. **Lock it in** with a regression check that fails if the problem comes back.

## 1. An isolated stack

```bash
./opentr.sh fresh-list                                   # pick an unused port offset
./opentr.sh start dev --fresh perf1337 --port-offset 300 --no-bindmount --build
```

The load scripts assert this stack before they run (`code=image`, schema at head, healthy), so a
hot-reload stack or one built from another checkout is refused with a `Fix:` line.

Never run this against the dev stack: the seed tool and the driver refuse its ports. Check the host
is quiet first (`uptime`); concurrent builds or test suites make timings meaningless.

`build_snapshot.sh` and `run_profile.sh` enable the statistics extensions for you on first use; to do it
earlier, or by hand, this stack only, one command (it loads
`pg_stat_statements` and `auto_explain` through `ALTER SYSTEM`, restarts postgres and the backend
through `./opentr.sh restart-db` / `restart-backend`, creates the extension, and verifies it; it
refuses the live, stock and `ot-reltest-*` stacks and is a no-op when already loaded):

```bash
python3 scripts/lib/stack_target.py prepare --fresh perf1337 --pg-stat-statements
```

The SQL lives in `PGSS_SETTINGS` in `scripts/lib/stack_target.py`. The library list is written
**unquoted**; a quoted `'a,b'` is stored as one library name and Postgres then fails to start.

## 2. Seed and snapshot

```bash
./scripts/bench/seed-query-review.sh --fresh perf1337                        # the default shape
./scripts/bench/seed-query-review.sh --fresh perf1337 --files 1000 --users 50 --segments-per-file 10
```

The default shape is 100,000 files, 1,000,000 speakers and 10,000,000 segments (about 30 minutes;
the segments are 80% of that, so `--segments-per-file` is the lever for a quick run). Data is derived
deterministically, so two seeds are identical. Identities: `perf-1@loadtest.invalid` (admin),
`perf-2@...` (heavy owner, 20,000 files), `perf-3@...` (ordinary user), password `loadtest-password` (synthetic identities, valid only on the isolated stack).

Snapshot straight after seeding so every comparison starts from identical data
(`scripts/bench/perf/load/tools/build_snapshot.sh FRESH OUT.dump` does the seed, `ANALYZE`, dump and
sha256 in one go; `--from-snapshot OLD.dump` upgrades an older snapshot by adding only the
activity rows with `--activity-only`, realigning every id sequence and making `perf-1` a super
admin):

```bash
export PERF_DIR=perf-data && mkdir -p "$PERF_DIR"
docker exec "$PG" pg_dump -U postgres -Fc -d opentranscribe > $PERF_DIR/seed-perf1337.dump
sha256sum $PERF_DIR/seed-perf1337.dump
# restore for a run, then ANALYZE:
docker exec -i "$PG" pg_restore -U postgres -d opentranscribe --clean --if-exists < $PERF_DIR/seed-perf1337.dump
```

(`PG` is the stack's Postgres container, found by compose project label, never by a name grep.)

## 3. Drive the endpoints

```bash
scripts/bench/perf/query-review/drive.py run --check-routes --base-url http://localhost:5474
scripts/bench/perf/query-review/drive.py run --base-url http://localhost:5474 --out <run dir> --repeat 20
scripts/bench/perf/query-review/drive.py summarise --calls <run dir>/calls.csv \
    --access-log <run dir>/access.log > <run dir>/driver.csv
```

`calls.csv` is written row by row, a client timeout is recorded as status 599, and an endpoint slower
than `--slow-ms` is capped at `--slow-repeat` calls. The summary pairs each call with its own
access-log line, so the per-request statement count (`dbq`) is attributed per identity and per
variant. A statement count that grows with the number of rows is an N+1.

## 4. Replay and compare queries

Each `scripts/bench/perf/query-review/queries/<id>.sql` is one hot statement; `<id>.after.sql` is its
rewritten form. `C1` to `C3` are controls that no change should affect.

```bash
PG=<fresh postgres container> scripts/bench/perf/query-review/explain.sh <run-id> [id ...]
```

It runs one discarded warm-up and five measured executions inside `BEGIN ... ROLLBACK`, and writes
the median, buffer counts and plan node types. A query that needs data the seed leaves empty gets a
`queries/setup/<id>.sql`, run first in the same rolled-back transaction.

## 5. Compare before and after

- Same dump, `ANALYZE`d, same settings. Any settings difference voids the pair.
- Run the controls in both runs. If a control moves by more than 15% the pair is noise; re-run on a
  quiet host.
- For a rewrite, run `<id>.sql` and `<id>.after.sql` back to back on the same snapshot and compare
  results as well as time.
- For an index, measure with it absent, build it the way production does, `ANALYZE`, measure again,
  and check the plan uses it.
- Record the table (median, statement count, shared hits) with the change.

A fix is warranted when the median for a page read is above 100 ms at seed scale, or the statement
count grows with rows.

## 6. Regression checks

Statement counts that must not grow with rows use `backend/tests/fixtures/query_budget.py`:

```python
from tests.fixtures.query_budget import count_at_two_sizes

def call(size):
    seed_tasks(db_session, user, size)
    responses[size] = client.get("/api/tasks?page_size=100", headers=headers)

def control(size):
    assert len(responses[size].json()["items"]) == size

count_at_two_sizes(call, db_session.connection(), budget=6, control=control)
```

It runs `call` at two sizes (2 and 12 rows by default), counts logical statements
(`before_execute`) and cursor executions (`before_cursor_execute`) on each, and fails when either
count differs between the sizes or passes `budget`. The control is mandatory: it asserts the
response held each size's rows, so an empty result cannot pass. Keep the sizes below
`insertmanyvalues_page_size` (the helper refuses otherwise), past which one insert becomes several
cursor executions.

Plan tests use `backend/tests/app_plan.py`:

```python
from app_plan import assert_index_used, assert_no_seq_scan, explain_last

plan = explain_last(db_session, lambda: queries.access_row(db_session, file_uuid))
assert_index_used(plan, "media_file_uuid_key")
assert_no_seq_scan(plan, "media_file")
```

`explain_last` captures every statement the call issued through SQLAlchemy's
`before_cursor_execute` event and re-runs the last one as `EXPLAIN (FORMAT JSON)` with its own
parameters, as the application role, inside a savepoint that is always rolled back. It refuses a
plan with a JIT section or one that spilled to disk (`analyze=True`, `buffers=True` add
`ANALYZE` and `BUFFERS`; `scanned`, `rows_read` and `buffers_touched` read them). By default it
asserts the planner's own choice, so seed the table and `ANALYZE` it first; `forced=True` sets
`enable_seqscan = off`, which proves only that an index can serve the query. Assert index and
node names (`assert_no_sort`, `subplans`, `assert_scope_in_index_cond`), never costs.

Seed a plan test once, not per test. The module declares its world as data and its tests take
`seed_session` (a rolled-back session on the module's own copy) and `seed_handle` (what the
recipe returned):

```python
def _seed(conn):  # an AUTOCOMMIT connection to the database being built
    ...  # INSERT ... SELECT FROM generate_series(...)
    return {"user": user_id}  # JSON only: ids, strings, numbers


PLAN_SEED = Seed(_seed, defer_foreign_keys=("speaker",))
```

`backend/tests/fixtures/seed_cache.py` builds `ot_seed_<key>` once: a copy of the migrated
template, the recipe, `VACUUM (ANALYZE)` of every table that holds rows, then frozen as a
template. Each module gets a `CREATE DATABASE ... TEMPLATE` copy, statistics included, and it is
dropped when the module ends. The key covers the recipe's source file, the files named in
`Seed.sources`, the schema, and the UTC date when `time_relative=True`. `defer_foreign_keys`
drops the foreign keys touching those tables for the load and re-adds them validated, so every
row is still checked (PostgreSQL, "Populating a Database"). A template older than seven days, or
an older key of the same recipe, is evicted.

## Adding a new hot path

1. Add the suspect endpoint to `USER_CALLS` or `ADMIN_ONLY` in `drive.py`.
2. Add its statement as `queries/<id>.sql` (and `<id>.after.sql` for the fix). The test
   `backend/tests/unit/tooling/test_query_review_sql_files.py` plans every file against the current schema.
3. Measure, fix, measure again as above.
4. Add a `count_statements` or plan-shape test beside the endpoint's other tests, and prove it red on
   a `git archive HEAD` tree before relying on it.

Next: [load testing with concurrent users](./load-testing.md) and [pipeline timing](./pipeline-timing.md).
