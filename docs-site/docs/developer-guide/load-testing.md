---
title: Load testing with concurrent users
description: Prepare an isolated stack and a seeded or fast-built dataset, then run a Locust profile against it.
---

## Concurrent users

A concurrent-user run measures what many requests at once do to each other: the database pool, the
API's worker threads, Redis, the Celery queues, the GPU workers and WebSocket fan-out. The scenario
is [Locust](https://docs.locust.io/en/stable/) under `scripts/bench/perf/load/`. Personas, load shapes, fault injection and result files are on
[Load profiles and results](./load-profiles.md).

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
use (the `ALTER SYSTEM` block lives there; see [section 1](./performance-testing.md#1-an-isolated-stack)). It is a no-op once loaded. You can run that command yourself to do it earlier.
The setting lives in the data volume's `postgresql.auto.conf`, so a `pg_restore` of a snapshot keeps it.

Seed it with the flags the personas need (cached waveforms are off in the query review's
default shape), snapshot, and restore the snapshot before each run so every run starts from
identical data ([section 2](./performance-testing.md#2-seed-and-snapshot)), then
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
every time. Every subcommand except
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

The seed writes rows only; no stored object exists behind a seeded file. Background tasks that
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
