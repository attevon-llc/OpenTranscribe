---
title: Load profiles and results
description: Locust personas, load shapes, engine fault injection, the run directory and how to read a load result.
---

Part of [load testing](./load-testing.md#concurrent-users): prepare the stack there first.

## Personas and what they cover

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

## Who the people are (the realistic mix)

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
- Writes undo themselves in the same task, like every other persona.

## Load shapes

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
  export the `DEV_RATE_LIMIT_*` variables from [Prepare the stack](./load-testing.md#prepare-the-stack) for it: the `rate limited
  (429)` rows in `locust_failures.csv` are the result, and the question is whether sign-in,
  search and chat limits protect the server without locking out ordinary users.
- **`herd` and `hot-file`** need the raised sign-in limit, and `hot-file` pins the heavy owner
  (`perf-2`) and takes the oldest file of its first listing, so every session lands on the same
  rows. Its comment add/delete is where a deadlock between writers would show.
- A `waves` or `soak-*` run's length is a parameter, never a different shape.

### The long soaks are ready but not routinely run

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

### Engine faults under load (`--faults`)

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

## What a run directory holds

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

## Reading the result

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
