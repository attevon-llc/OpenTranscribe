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
is [Locust](https://docs.locust.io/en/stable/) under `scripts/bench/perf/load/`. Preparing the stack,
the personas, the load shapes, fault injection and the result files are described below.

It uses the same isolated `--fresh` stack and seed as above and refuses anything else. Locust
needs its own venv (it patches the standard library with gevent):

```bash
python3 -m venv locust-venv
locust-venv/bin/pip install -r scripts/bench/perf/load/requirements.txt
export LOCUST=locust-venv/bin/locust
```

Prepare the stack as below, then run a profile on a quiet host:
`scripts/bench/perf/load/run.sh --fresh perf1337 --profile ramp` (or `smoke`, `steady`, `spike`, `soak`, `pipeline`).

### Tiers T1 to T3: the fast-built dataset

For the data-scale tiers (S, T1, T2, T3: 10 to 10,000 users) build the library from a seed bundle with
`./opentr.sh scale-data plan|build|verify|snapshot|restore|reset-run|clean`; `./opentr.sh scale-data` lists
the subcommands. A fast-built dataset counts only after `scripts/bench/perf/load/tools/fidelity_ab.py`
shows it loads the stack like a realistic one. The flags, the bundle layout and what a clone changes are in
[The fast-built dataset](#the-fast-built-dataset-opentrsh-scale-data) below.

Each run directory holds per-endpoint percentiles, a 5-second resource sampler CSV and
`summary.md`, a report with a pass/fail verdict against `scripts/bench/perf/load/thresholds.toml`.
Compare runs only on the same snapshot, settings and host load. A p95 that climbs while Postgres is
idle and connections sit at pool capacity is pool or thread saturation, not slow SQL. To turn
results into a sizing decision, see [Scaling and Sizing](../operations/scaling-and-sizing.md).

### Prepare the stack

The development overlay's per-IP limits suit a few people, not hundreds of simulated users
sharing one client IP. Raise the ones a load test trips **when starting the fresh stack** (the
shell environment overrides `.env` for compose), and start the mock LLM for the chat users:

```bash
export DEV_RATE_LIMIT_AUTH_PER_MINUTE=100000          # every simulated user logs in once
export DEV_RATE_LIMIT_DIRECTORY_PER_MINUTE=100000      # GET /files/owners, per IP
export DEV_RATE_LIMIT_AUTH_METHODS_PER_MINUTE=100000
export DEV_RATE_LIMIT_SEARCH_PER_MINUTE=100000         # per user; think time keeps it low anyway
./opentr.sh start dev --fresh perf1337 --port-offset 300 --with-mock-llm --no-bindmount --build
```

The stack must be built this way: `run.sh` asserts the image is this checkout's code (`code=image`),
the schema is at head, the services are healthy and the backend container has the raised limit
(`cenv:backend:RATE_LIMIT_AUTH_PER_MINUTE=100000`), and exits with the library's code (22 to 25;
`scripts/CLAUDE.md`) and a `Fix:` line otherwise.

`pg_stat_statements` needs no manual step: `build_snapshot.sh` and `run_profile.sh` run
`python3 scripts/lib/stack_target.py prepare --fresh perf1337 --pg-stat-statements` for you on first
use (the `ALTER SYSTEM` block lives there; see section 1). It is a no-op once loaded. You can run that command yourself to do it earlier.
The setting lives in the data volume's `postgresql.auto.conf`, so a `pg_restore` of a snapshot keeps it.

Seed it with the flags the personas need (cached waveforms are off in the query review's
default shape), snapshot, and restore the snapshot before each run so every run starts from
identical data (section 2 above), then
`ANALYZE`:

```bash
./scripts/bench/seed-query-review.sh --fresh perf1337 --waveform-pm 1000
# a quick shape for smoke runs:
./scripts/bench/seed-query-review.sh --fresh perf1337 --waveform-pm 1000 --files 2000 --users 100 --segments-per-file 20
```

To add the activity rows to a database that already holds the seed (a restored snapshot), use
`--activity-only`; it leaves every existing row alone and realigns the id sequences. To build a new
snapshot with its sha256: `scripts/bench/perf/load/tools/build_snapshot.sh perf1337 ~/seed.dump`.

Identities: `perf-1` super admin (the audit-log page is super-admin only), `perf-2` heavy owner (20,000 files), `perf-3` the first
organization's admin, then `perf-4` .. `perf-<users>` split into blocks so personas never share a
person: viewers 55%, editors 15%, chat users 10%, socket listeners 10%, pipeline uploaders 10%.
Password `loadtest-password`. Pass the seed's `--users` to Locust as `-- --seeded-users N` when
it is not 1,000.

A run that hits 429s is measuring the rate limiter; the scenario reports those as
`rate limited (429)` failures so they are never mistaken for slowness. Chat turns are limited to
20 a minute **per client address** in the code (not configurable), so the chat users are a fixed
count (`--chat-users`, default 8, 1 in smoke) rather than a share of the crowd.

The team lead also queues a PDF or DOCX transcript export (`files.export_document`, tagged
`write`, weight 1) because each one is a render on the download worker; the load is the queued
job, and the job stream is not opened.

#### The fast-built dataset (`./opentr.sh scale-data`)

For tiers T1 to T3 the seed above is replaced by a library built from a **seed bundle** (a small,
hashed set of real files with their speakers, segments and search documents, vectors included).
`build` clones it into N users with fixed remapping, so the same dataset id gives the same library
every time. Design: `docs/design/multi-user-scale-test_plan.md` section 7. Every subcommand except
`plan` refuses a target that is not a `--fresh` stack.

```bash
./opentr.sh scale-data plan --dataset t1 --tier T1                    # exact row counts, no stack
./opentr.sh scale-data seed-synthetic --fresh seedstack --owner admin@example.com --name synth --meetings 50
./opentr.sh scale-data seed-export --from-stack --fresh seedstack --name private1 [--owner EMAIL] [--api-url URL]
export OTLOAD_BOT_PASSWORD=...                                         # never read from a file
./opentr.sh scale-data build  --fresh perf --dataset t1 --tier T1 --bundle synth [--orgs 4] [--media rows|stub|copy]
./opentr.sh scale-data verify --fresh perf --dataset t1 [--bundle synth]
./opentr.sh scale-data snapshot|restore --fresh perf --name base       # stop the backend and workers first
./opentr.sh scale-data reset-run --fresh perf --dataset t1             # drop what a load run added
./opentr.sh scale-data clean --fresh perf --dataset t1 --yes
./opentr.sh scale-data seed-rows --fresh perf1337 ...                  # the query-review row seed above
```

Bundles live in `loadtest-results/seed/<name>/` and datasets in `loadtest-results/datasets/<id>/`
(`manifest.json`, `files.jsonl`, `roster.jsonl`); neither is committed. A bundle from a private
corpus stays local.

What a clone is: users `<dataset>-<n>@loadtest.invalid` (one password, from `OTLOAD_BOT_PASSWORD`,
hashed once); files, speakers and segments with the seed's speaker names replaced per clone and
light sentence jitter; search documents with Gaussian noise on every vector (sigma 0.02,
renormalised) so HNSW does not hold identical points; one canary token per file, written into its
first transcript segment and first chunk; upload times spread over twelve months on a workday
rhythm; per-user tags, collections (20 % shared), comments and tag links drawn from
`population.yaml`. With `--orgs N` the users are spread over N organizations and every row and
document carries its tenant stamp; organization tags are shared by the members. Every row and
document is selectable by its mark (the login pattern, `metadata_important.loadtest`, and the
`loadtest_dataset` keyword on search documents).

Postgres is written with `COPY` in foreign-key order, committed every 50,000 rows, then
`ANALYZE`d. OpenSearch is written with the bulk helper in 8 MB requests with refresh and replicas
suspended and restored to the values read first. `--media stub` stores a one-second WAV per file;
`--media copy` copies the seed object; `rows` (default) stores nothing, so a media request 404s.

`verify` runs the plan's items 1 to 5: database against search documents per file and orphans in
both directions, zero unstamped rows, a 1 % object sample (media modes other than `rows`),
`/api/search/index-health`, a 20-bot API check including the cross-tenant canary (a bot must not
find another bot's canary phrase, and must be refused another bot's file), and the JSON shape of
the main GETs against `shapes.json` recorded in the bundle (`seed-export --api-url`, owner
password in `OTLOAD_SEED_OWNER_PASSWORD`). Without `--api-url` the HTTP items print
`not-measured` and the command exits 4. Item 6 is `tools/fidelity_ab.py` (see the fast-built dataset section).

Drive a built dataset with `locust ... --roster loadtest-results/datasets/t1/roster.jsonl`: the
roster's bots fill the identity pools from `perf-4` up (they wrap if the pool is larger); the
admin, heavy-owner and organization-admin personas still need the query-review seed's
`perf-1` to `perf-3`.

`reset-run` removes rows above the built id blocks that belong to the dataset's users (what a
run's bots created). It does not revert in-place edits to built rows: restore a snapshot for that.

#### What the seed does not give a route

Each of these changes which code path a route runs, so read a result with them in mind: the seed
does not set `search.opensearch_model_id` (set it after the restore or neural search is not
measured); seeded files have no analytics or `summary_data`, so the first `files.detail` of each
computes and writes them; seeded speakers have no voiceprints in the index, so every
`get_speaker_embedding` is a 404; files under a legal hold answer `collections.add_media` with
409, which the persona accepts.

#### Seeded files have no media objects (quiet the background repair first)

The seed writes rows only; no MinIO object exists behind a seeded file. Background tasks that
touch media (embedding repair, thumbnails, redaction backfill) therefore fail on those rows
forever and can make the stack noisy enough to void a run. They are not skipped by a marker in
the code (a seeded row is real data to every one of those tasks), so before a measured run:

```bash
c() { docker ps -q --filter label=com.docker.compose.project=otfresh-NAME --filter label=com.docker.compose.service=$1; }
# the consistency check and search maintenance skip while any reindex_lock:* key exists
docker exec "$(c redis)" sh -c 'redis-cli ${REDIS_PASSWORD:+-a "$REDIS_PASSWORD"} --no-auth-warning SET reindex_lock:loadtest-suppress 1 EX 43200'
```

then wait for the boot-time thumbnail backfill to finish (the cpu worker's CPU falls below
about 150%) and record `uptime` before each run. Fresh stacks only: never set that key on a live one.

### Personas and what they cover

| Persona | Who | Tasks |
|---|---|---|
| `Viewer` (55%) | ordinary people | gallery and filters (search, tag, speaker, sort, legal hold, hidden, shared), collections, trash, a file's page (detail, transcript pages, comments, speakers, tags, collections, analytics, summary, suggestions, waveform, media presign), subtitles, exports and captions, search with suggestions and counts, speakers/profiles/clusters, tasks, settings pages |
| `HeavyOwner` (1) | perf-2 | the viewer's pages over the largest library |
| `Editor` (10%) | ordinary people | comments, tags, collections, segment text, speaker create/rename/reassign/merge, hide/unhide, analytics reprocess, an abandoned upload; with `gpu`, a real recording uploaded and followed to "completed" |
| `ChatUser` (fixed) | ordinary people | chat history; chat turns against `mock-gpt` and long streams against `mock-slow` (time to first token and to the end of the answer) |
| `Administrator` (1) | perf-1 | statistics, users, audit log, quarantine, legal holds, takedowns, stuck files, index health, every settings read |
| `OrgAdmin` (1) | perf-3 | org audit log, holds, quarantine, policy, erasures; only where the edition switches those pages on (the community edition does not, and it stops) |
| `WebSocketListener` (25%) | ordinary people | holds a `/api/ws` socket, pings it every 20-40 s (echo round trip) and counts notifications |
| `PipelineUploader` | pipeline block | `pipeline` profile only: upload, wait for "completed", purge, repeat |

`routes.py` maps every OpenAPI tag group to the personas that call it (`GROUP_PERSONAS`) or
gives the reason it is left out (`EXCLUDED_GROUPS`: health probes, SCIM provisioning, one-off
migrations, watch sources, directory sync, storage audit, support-access grants).
`backend/tests/unit/startup/test_load_scenario_routes.py` derives the same map from a recorded run and
fails when they differ, when a new group appears, or when a request is not in `openapi.json`.

### Who the people are (the realistic mix)

`personas_roles.py` models people by who is at the keyboard. The `knee`, `waves`, `egress`,
`leak` and `soak-*` profiles run only this mix. The weights are **reasoned assumptions, not
measurements** (there is no production telemetry to copy); change them in the class `weight`,
in review, when real usage says otherwise.

| Persona | Weight | Share | What they do, and why that share |
|---|---:|---:|---|
| `Researcher` | 40 | 44% | Searches (keyword 2 in 3, hybrid 1 in 3, with suggestions and counts), opens transcripts, finds files by phrase, browses a collection; a few chat over a collection. Searching and reading is the product, so they are the largest group. |
| `WatcherBot` | 18 | 20% | A background tab holding the `/api/ws` socket. Most open tabs have nobody looking at them. |
| `StatusPoller` | 12 | 13% | A tab left on the upload page: polls active tasks and file status every 5 to 10 s, the way the SPA does while its socket is down. |
| `TeamLead` | 12 | 13% | Gallery and collections, shares, summaries, exports; occasionally curates a collection. A few people per team. |
| `SpeakerCurator` | 8 | 9% | Works the speaker inbox: clusters, suggestions, identity history; names and merges speakers. The rarest role and the only heavy writer on speakers. |

Rules that keep it honest:

- **Phrasebook.** Search terms and chat questions come from `phrasebook.py`: words and two-word
  windows from the transcript pages the person has opened, plus speaker, tag and collection
  names. They are never random strings, and the choice is among phrases already seen. An empty
  phrasebook (the very first search) falls back to three common words.
- **Chat is budgeted.** Chat turns are limited to 20 a minute per client address, so only the
  first `--chat-users` researchers (default 8) chat. They scope a chat to a whole collection 7
  times in 10, else to a few files.
- **Cross-tenant canary.** Researchers, curators and team leads also ask for a file another
  identity listed and must be refused (403 or 404). A 200 shows as a failure of
  `files.detail cross-tenant canary`, which `thresholds.toml` holds to zero hits.
- **Sharing is read-only.** Team leads read a collection's shares but do not create them: a
  share needs a second real user and would write to someone else's account.
- Writes undo themselves in the same task, like every other persona (see Rules).

### Load shapes

Locust runs one `LoadTestShape` per run. `ProfileShape` in `locustfile.py` is that class; it asks
the `--load-profile` chosen in `profiles.py` for the user count, spawn rate and persona classes
on every tick, so each shape is a profile, and `profiles.py` stays importable without Locust for
the unit tests (Locust docs, "Custom load shapes").

| Profile | Shape | Personas | Defaults (override with `-- --target-users N --ramp-rate R --hold S --steps a,b,c`) |
|---|---|---|---|
| `smoke` | a few people, one minute | web | 10 users |
| `steady` | held | web | 100 users, 900 s |
| `ramp` | step up, hold each | web | 100, 250, 500, 1000; 600 s each |
| `spike` | 0 to N in ~10 s, hold, back to 0 | web | 500 users, 120 s |
| `soak` | moderate, 90 min | web | 200 users |
| `pipeline` | real uploads through the GPU workers | uploader | 4 users, 30 min |
| `knee` | small even steps to find the saturation point | people | 10, 25, 50, 100, 150, 200, 300, 400, 500; 180 s each |
| `waves` | one compressed business day: morning ramp, lunch dip, second peak, evening tail | people | 200 users at the peak; `--hold` is the day's length, 1800 s |
| `herd` | the login herd: N people sign in within about 5 s, then keep signing in for a minute | login herd | 300 users |
| `hot-file` | everyone on one file: many sessions of one account read and annotate its first file | hot file reader | 200 users, 300 s |
| `egress` | many people behind one client address (every simulated user already shares yours) | people | 500 users, 600 s |
| `leak` | the 20-minute leak run: memory and connection growth | people | 100 users, 1200 s |
| `soak-8h`, `soak-24h` | the long soaks | people | 200 users; `--hold` is the duration (8 h, 24 h) |

- **`egress` is only meaningful with the per-IP limits left at the stack's defaults.** Do not
  export the `DEV_RATE_LIMIT_*` variables from "Prepare the stack" for it: the `rate limited
  (429)` rows in `locust_failures.csv` are the result, and the question is whether sign-in,
  search and chat limits protect the server without locking out ordinary users.
- **`herd` and `hot-file`** need the raised sign-in limit, and `hot-file` pins the heavy owner
  (`perf-2`) and takes the oldest file of its first listing, so every session lands on the same
  rows. Its comment add/delete is where a deadlock between writers would show.
- A `waves` or `soak-*` run's length is a parameter, never a different shape.

#### The long soaks are ready but not routinely run

`soak-8h` and `soak-24h` exist and are tested for their schedule, but they are **not part of any
routine or release run**; the fast, short profiles (`smoke`, `knee`, `leak`) are the default.
Prove the wiring with a short override instead of waiting hours:

```bash
scripts/bench/perf/load/run.sh --fresh perf1337 --profile soak-8h -- --target-users 10 --ramp-rate 10 --hold 120
```

That is a two-minute run of the 8 h shape (the same users, personas and verdict). Fault
injection (`--faults`, below) and multi-GPU ingest (start the fresh stack with `--gpu-scale`: one
engine per card in `ENGINE_GPU_DEVICE_IDS`, `deploy/compose/docker-compose.engine-scale.yml`) are built. Only
Kubernetes load runs are a follow-up (they wait on #864).

#### Engine faults under load (`--faults`)

`--faults` runs `fault_inject.py` beside Locust: every 180 s, three times, it restarts the stack's
`ot-engine` container (`docker restart -t 120`, the engine drains and then reloads its models,
answering 503 meanwhile) or stops it for 60 s (connection refused), alternating. Graceful stops
only, never a signal to a process. It proves the engine-role self-healing
(`backend/app/services/engine_roles/`): retries stay bounded, work the engine cannot serve parks as
a visible `waiting` task row, and `system.health_check` re-drives it once the role is ready.

```bash
scripts/bench/perf/load/run.sh --fresh perf1337 --profile soak --mix mixed-gpu --faults
python3 scripts/bench/perf/load/fault_inject.py --fresh perf1337 --out "$RUN" --rounds 2 --every 300
```

Use a profile that uploads (`--mix mixed-gpu` or `pipeline`) and lasts longer than the rounds, so
the faults land on indexing and voiceprint work in flight. After the last fault it samples until
no `search_indexing` / `speaker_embedding` row waits, at most 25 minutes (two re-drive passes).
`faults.csv` holds the waiting / pending / in-progress counts over time, `faults.json` the verdict
(`healed`, the most rows seen waiting, seconds from the last fault to healed), `faults.log` its output and any error.
`run.sh` exits 1 when the stack did not heal, even if every latency limit held.

### What a run directory holds

| File | What |
|---|---|
| `env.txt` | date, commit, profile, mix, raised `DEV_*` limits, `uptime` |
| `locust_stats.csv` | per endpoint (route name + label): count, failures, p50 / p95 / p99. Streams are `SSE` rows (`mock-gpt first token`, `... whole answer`), the socket `WS` rows (`connect`, `echo round trip`, `notification <type>`), the pipeline a `PIPELINE upload->completed` row |
| `locust_failures.csv` | failures by cause: `rate limited (429)`, `session lost (401)`, `HTTP <code>`, `no response` |
| `locust_stats_history.csv` | percentiles over time (`--csv-full-history`) |
| `samples.csv` | every 5 s: `pg_stat_activity` by state, connections idle in a transaction for over 1 s, the oldest transaction, the API's own connections against its pool capacity (`pgapi`, from Postgres), `db_pool_*` and `http_requests_in_flight` (from the API, so missing when it is saturated), every Celery queue's depth, CPU and memory of each container of this stack (by compose project label), memory and utilisation of the sampled GPUs, and the host's load average and `/proc/pressure` (PSI) |
| `holders.csv` | who holds a transaction open for over a second or waits on a lock: pid, application, client address, wait event, transaction age, `pg_blocking_pids`, the first 200 characters of the query |
| `pgss.csv`, `<service>.log.gz` | (`tools/run_profile.sh`) the top 40 statements with `queryid` and the full query; the backend log and the log of every other service of the compose project |
| `summary.md` | the report: verdict, per-endpoint table with limits, failures by cause, percentile history, sampler min/mean/max, pool saturation, memory growth |
| `report.html`, `locust.log`, `sampler.log` | Locust's own report and both logs |

The limits are in `thresholds.toml` and are the SLOs of issue #1174: page reads p95 300 ms,
keyword search 800 ms, hybrid search 1.5 s, writes 500 ms, login 800 ms, chat first token 5 s, errors 0.1%,
no deadlock (`pg_stat_database.deadlocks`, last sample minus first), no cross-tenant canary
hit (and the canary must have run), no connection idle in a transaction for over a second, the
pool saturated in at most 5% of samples, at least 80% of sampler sweeps producing data, memory
growth under 25% along the second half of the run (a fitted line, so warm-up is not a leak; fewer than 8 samples print `too few` and are not a pass). `mock-slow` sleeps 45 s by design, so its first token is judged as that delay plus 5 s. The pool limit is judged against `UVICORN_WORKERS x (DB_POOL_SIZE + DB_MAX_OVERFLOW + 1)` and counts only connections that are not idle. Change them there, in review.

### Reading the result

- A p95 that climbs with users while Postgres CPU stays low, and the API's `pgapi` connections sit
  at capacity, is pool or threadpool saturation, not slow SQL: see the plan's section on pool and
  threadpool sizing before tuning anything.
- A climbing p95 with the backend container at 100% of one core is one API process saturated;
  `UVICORN_WORKERS` (default 2) adds processes. **Measure the process model that ships:** a plain
  `--fresh` dev stack runs one `--reload` process. Use `./opentr.sh start dev --fresh NAME
  --no-bindmount`, which starts the backend through the image's `backend/scripts/api-start.sh` with
  `UVICORN_WORKERS` processes (default 2; export `UVICORN_WORKERS=1` for the A side of an A/B), and
  confirm `ps` in the container shows the supervisor plus N workers. The API's connections are
  `application_name = 'opentranscribe-api'` in `pg_stat_activity`.
- A slow `WS echo round trip` with fast HTTP reads points at the event loop, not the database.
- In a soak, container memory that keeps rising, or connections that keep growing in
  `pg_stat_activity`, is a leak; the summary flags memory growth.
- Compare runs only on the same snapshot, settings and host load, as the query review does.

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

## Pipeline timing: queries and recipes

The marker set is the columns of `FilePipelineTiming` in `backend/app/models/pipeline_timing.py` (Redis
key plus `_ms`), grouped by stage in the order the code sets them: client hash and put, API ingress
(which markers appear depends on the `http_flow`: `legacy`, `presigned` or `url`; none on a reprocess),
preprocess, GPU or engine, postprocess, `completion_notified`, then the fire-and-forget enrichment
(`search_index_*`, `speaker_upsert_*`, `waveform_*`). The `VRAMProfiler` writes a separate
`gpu:profile:{task_id}` blob with per-phase sub-timings and VRAM deltas.

### Reading the data

```bash
redis-cli -h localhost -p 6379 HGETALL benchmark:<task_id>      # live hash, 24 h TTL
curl -H "Authorization: Bearer <admin token>" http://localhost:5174/api/admin/timing/<task_id>
curl -H "Authorization: Bearer <admin token>" "http://localhost:5174/api/admin/timing-summary/recent?limit=50"
```

```sql
-- p50/p95 user-perceived wall-clock over the last 24 hours
SELECT percentile_cont(0.5)  WITHIN GROUP (ORDER BY user_perceived_duration_ms) / 1000.0 AS p50_s,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY user_perceived_duration_ms) / 1000.0 AS p95_s,
       count(*) AS n
FROM file_pipeline_timing
WHERE created_at > now() - interval '24 hours' AND user_perceived_duration_ms IS NOT NULL;

-- Steady state only: drop first-on-worker outliers
SELECT avg(user_perceived_duration_ms / 1000.0) AS avg_s, count(*) AS n
FROM file_pipeline_timing
WHERE gpu_worker_cold = 'false' AND created_at > now() - interval '24 hours';
```

### Benchmarking recipes

- A single reprocess: `python scripts/bench/benchmark_e2e.py --file-uuid <uuid> --detailed`.
- A fresh upload, ingress to indexed: `python scripts/bench/benchmark_e2e.py --mode upload --fixture-file <f> --iterations 3 --detailed`.
  Each iteration creates a new file; the `file_pipeline_timing` rows are found by the `file_uuid` in the CSV.
- Contention: `python scripts/bench/benchmark_concurrent_uploads.py --fixture-file <f> --n 8` uploads in parallel
  and reads p50/p95 per stage; head-of-line blocking shows in the queue rows.
- Regression guard: record a baseline with the pre-change code, rerun the same fixture after each change and
  diff. The targeted stage should move and every other stage stay within 10%.

### Interpretation notes

- `user_perceived_duration_ms` is the headline number; `fully_indexed_duration_ms` is the secondary one
  (search and enrichment can lag completion by 1-5 s, far more under load).
- The first task after a worker restart carries a model-load penalty: filter with `cpu_worker_cold = 'false'
  AND gpu_worker_cold = 'false'` for steady state. Containers share the host clock, so cross-process
  timestamps subtract directly.
- Reprocess runs have no HTTP markers; the headline falls back to `completion_notified - dispatch_timestamp`.

### Debugging

- No Redis hash: check `ENABLE_BENCHMARK_TIMING=true` in `.env` and that the container was restarted since.
- Hash present but no `file_pipeline_timing` row: look for `Failed to persist pipeline timing row` in the logs.
- Markers in Redis but not in the CSV: `calculate_stages` in `scripts/bench/benchmark_e2e.py` must be current.
