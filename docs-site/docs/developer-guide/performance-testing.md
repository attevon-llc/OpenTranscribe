---
---

# Scale and query performance testing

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

## Concurrent users

A concurrent-user run measures what many requests at once do to each other: the database pool, the
API's worker threads, Redis, the Celery queues, the GPU workers and WebSocket fan-out. The scenario
is [Locust](https://docs.locust.io/en/stable/) under `scripts/bench/perf/load/`; the runbook, with one
command per profile, the personas, the thresholds and the sampler, is
[`scripts/bench/perf/load/README.md`](https://github.com/attevon-llc/OpenTranscribe/blob/master/scripts/bench/perf/load/README.md).

It uses the same isolated `--fresh` stack and seed as above and refuses anything else. Locust
needs its own venv (it patches the standard library with gevent):

```bash
python3 -m venv locust-venv
locust-venv/bin/pip install -r scripts/bench/perf/load/requirements.txt
export LOCUST=locust-venv/bin/locust
```

Start the stack with the per-IP development limits raised and the mock LLM, seed it, restore the
snapshot and `ANALYZE`, then run a profile on a quiet host:

```bash
export DEV_RATE_LIMIT_AUTH_PER_MINUTE=100000 DEV_RATE_LIMIT_DIRECTORY_PER_MINUTE=100000 \
       DEV_RATE_LIMIT_AUTH_METHODS_PER_MINUTE=100000 DEV_RATE_LIMIT_SEARCH_PER_MINUTE=100000
./opentr.sh start dev --fresh perf1337 --port-offset 300 --with-mock-llm
./scripts/bench/seed-query-review.sh --fresh perf1337 --waveform-pm 1000
scripts/bench/perf/load/run.sh --fresh perf1337 --profile ramp      # or smoke, steady, spike, soak, pipeline, ...
```

### Tiers T1 to T3: the fast-built dataset

The query-review seed above is one shape. For the plan's data-scale tiers (S, T1, T2, T3: 10 to
10,000 users, with comments, tags, collections and search documents with vectors) build the library
from a seed bundle instead, with `./opentr.sh scale-data`:

```bash
./opentr.sh scale-data plan --dataset t1 --tier T1                       # exact counts first
OTLOAD_BOT_PASSWORD=... ./opentr.sh scale-data build --fresh perf --dataset t1 --tier T1 --bundle synth
OTLOAD_BOT_PASSWORD=... ./opentr.sh scale-data verify --fresh perf --dataset t1
locust ... --roster loadtest-results/datasets/t1/roster.jsonl
```

`seed-synthetic` makes the public bundle (it injects the synthetic corpus through the production
indexer, then exports it); `seed-export --from-stack` makes one from a private corpus, which stays
local. `build` clones the bundle into N users with deterministic remapping, vector jitter, one canary
per file and tenant stamps, writing Postgres with `COPY` and OpenSearch with bulk requests;
`verify` checks counts, stamps, objects, index health, the cross-tenant canary and response shapes;
`snapshot`, `restore`, `reset-run` and `clean` give every run identical starting data. A fast-built
dataset counts only after `scripts/bench/perf/load/tools/fidelity_ab.py` shows it loads the stack like a
realistic one. The flags, the layout of a bundle and what a clone changes are in the
[load runbook](https://github.com/attevon-llc/OpenTranscribe/blob/master/scripts/bench/perf/load/README.md#the-fast-built-dataset-opentrsh-scale-data).

Each run directory holds per-endpoint percentiles, a 5-second resource sampler CSV and
`summary.md`, a report with a pass/fail verdict against `scripts/bench/perf/load/thresholds.toml`.
Compare runs only on the same snapshot, settings and host load. A p95 that climbs while Postgres is
idle and connections sit at pool capacity is pool or thread saturation, not slow SQL. To turn
results into a sizing decision, see [Scaling and Sizing](../operations/scaling-and-sizing.md).

## Pipeline timing markers

The upload and transcription pipeline can record a wall-clock marker at every stage boundary, so
a slow file can be attributed to a stage. It is off by default. Set `ENABLE_BENCHMARK_TIMING=true`
in `.env` and run `./opentr.sh restart-backend`; with the flag off every call below is a no-op.

Every instrumented site calls one module, `backend/app/utils/benchmark_timing.py`:

- `mark(task_id, name)` writes one marker to the Redis hash `benchmark:{task_id}`.
- `stage(task_id, name)` is a context manager that writes `<name>_start` and `<name>_end`.
- `mark_many(task_id, {...})` writes several markers in one round trip.
- `set_context(task_id, {...})` attaches metadata such as `file_size_bytes` or `audio_duration_s`.
- `capture_queue_depth(task_id)` records the queue lengths and the in-flight count at dispatch.
- `mark_cold_start(task_id, worker_key)` records whether the task was the first on its worker.
- `fetch_all(task_id)` reads everything back.

Values are UNIX epoch seconds as strings; a duration is a subtraction. The Redis hash lives for
24 hours. When post-processing ends, `record_pipeline_timing` in
`backend/app/services/transcription/pipeline_timing_service.py` writes one row to the `file_pipeline_timing`
table, which has one epoch-millisecond column per marker. The columns of `FilePipelineTiming` in
`backend/app/models/pipeline_timing.py` are the marker reference: a marker with no column there
is not kept.

Two durations are derived by `build_row_payload` in the same service:

- `user_perceived_duration_ms`: from the HTTP request (or, without one, the dispatch) to the
  completion notification. This is the headline number.
- `fully_indexed_duration_ms`: from the same start to the last of the search-index, speaker,
  waveform, clustering, summary and post-processing end markers, when the file is fully
  searchable.

An administrator reads the data through `GET /api/admin/timing/{task_id}` (one task, Redis and
Postgres merged), `GET /api/admin/timing` and `GET /api/admin/timing-summary/recent`, or with SQL
on `file_pipeline_timing`. An empty table means the flag was off while the files ran.
