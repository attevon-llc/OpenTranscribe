# 05 Deployment footprints

- Status: planned
- Requirements: R9, R10, R14 ([list](00-requirements.md))
- Depends on: 04, 07, 11
- Work items: FP-1, FP-2, FP-4, FP-5

Issue #1403. Decisions: [D2, D5, D10](00-structural-decisions.md). Contracts:
[C2, C3, C9, C11](README.md#upgrade-and-compatibility).

Sources: the Celery workers guide (one pool and one concurrency per worker; `-Q`, `--hostname`;
`--max-tasks-per-child` recycles pool child processes, so it has no effect on a threads pool:
<https://docs.celeryq.dev/en/stable/userguide/workers.html>); the optimizing guide on prefetch
(<https://docs.celeryq.dev/en/stable/userguide/optimizing.html#prefetch-limits>); periodic tasks
(beat is not embedded in a worker in production:
<https://docs.celeryq.dev/en/stable/userguide/periodic-tasks.html>); Compose merge rules
(`command` and `healthcheck.test` are replaced, `environment` and `volumes` are merged by key:
<https://docs.docker.com/reference/compose-file/merge/>); `deploy.replicas` and
`deploy.resources` (<https://docs.docker.com/reference/compose-file/deploy/>).

**Paths.** Paths are written as they are at commit 874949b7d. Every work item of this plan runs
in phase 4, after the phase-2 moves, so it first resolves each path through the move ledger
(`inventory/move-map*.tsv`, `old path` to `new path`). The homes D2 and D4 fix are given in
brackets. New unit tests go in `backend/tests/unit/tooling/` (L4).

## Goal

A homelab user picks a size that fits the machine, from a laptop to a GPU workstation, and gets a
small, quiet stack that still uses every core and the GPU. The same code scales out in separate
containers for larger deployments.

## Measured

- The base compose file defines 21 services: 4 data services, 2 one-shots, the API, the engine,
  the frontend, docs, Flower, an internal RPC service, and **9 Celery containers**: 7 workers,
  one profile-gated scaled GPU worker, and beat.
- The 7 workers differ in pool and concurrency, not only in queues:

  | Service | Queues | Pool | Concurrency | Note |
  |---|---|---|---|---|
  | `celery-worker` | `gpu` | threads | 1 | The concurrency is how many jobs are handed to the engine at once |
  | `celery-cpu-worker` | `cpu`, `utility`, `voiceprint-upgrade` | prefork | 8 | Recycles a child after 20 tasks |
  | `celery-nlp-worker` | `nlp`, `celery` | prefork | 4 | |
  | `celery-embedding-worker` | `embedding` | prefork | 1 | "One model loaded in memory" (the comment in the base file) |
  | `celery-redaction` | `redaction` | threads | 2 | Runs under `nice`; sets `PRELOAD_REDACTION_MODELS=true` |
  | `celery-cloud-asr-worker` | `cloud-asr`, `engine` | prefork | 16 | Mostly waiting on a network stream |
  | `celery-download-worker` | `download` | prefork | 5 | Mostly waiting on the network; recycles a child after 10 tasks |

- Prefetch is one application setting, `worker_prefetch_multiplier=1` in
  `backend/app/core/celery.py`. No worker passes it on the command line.
- The queue list is code: `CeleryQueues.ALL` in `backend/app/core/queues.py` (11 queues). The
  routes are `backend/app/core/celery_routing.py`; `_validate_task_routes` in
  `backend/app/core/celery.py` checks them when a worker is ready.
- **17 overlays change a worker service by its name**: the image (`prod`, `lite`, `offline`, the
  dev file, `bench`, `local`), database credentials (`db-roles`), mounts (`backup`, `watch`),
  GPU reservations (`gpu`, `engine-scale`), environment (`pki`, `embeddings`, the mock and test
  sets, `demo`). A worker under a new service name would get none of it.
- The repo already turns a base service off from an overlay with `deploy.replicas: 0`
  (`docker-compose.lite.yml`, `docker-compose.demo.yml`). Its own comment says why: a profile
  cannot be unset by an overlay, and a profile set on a base service changes every install.
- The database connection budget is a test: `backend/tests/unit/test_db_connection_budget.py`
  sums pool size times processes over the workers of the base file.
- Three managers build compose chains: `opentr.sh` (developers), `opentranscribe.sh` (installs;
  `get_compose_files`), and `scripts/opentr-offline.sh` (offline installs; its own fixed list).
  The installed manager has no multi-GPU selection: `--gpu-scale` exists only in `opentr.sh`.
- Sizing dials that exist: `OPENSEARCH_JAVA_OPTS` (default 4 GB heap; the base file says 1 GB
  runs the default model only), `OT_ENGINE_GPU_PROFILE` and `OT_ENGINE_CPU_PROFILE` (the files
  under `engine/config/profiles/`), the per-worker concurrency variables in the table above.
- The fresh-install scenario already has a CPU switch: `TEST_USE_GPU=false` passes the
  installer's `--cpu` flag. No mock ASR overlay ships to installs.

Prior art for the pattern: one table of values per footprint; a merged worker holds the union of
the secrets and mounts of the workers it replaces, a trade to state openly.

## Design

| Footprint | Who | Layout | Compose chain | Proven by |
|---|---|---|---|---|
| `tiny` | Laptop, CPU only or a small GPU | Home; Flower and docs off; small search heap | user chain plus the home overlay; `--cpu` where there is no GPU | Scenario A with `--footprint tiny`, `TEST_USE_GPU=false` |
| `small` | One consumer GPU | Home | user chain plus the home overlay | Scenario A with `--footprint small` |
| `standard` | Workstation or server | Today's layout: one container per queue | today's chain, unchanged | Scenario A as it runs today |
| `scale` | Operator | One workload per queue, replicas | Not an installer choice. It is the Helm chart (plan 14). In compose, multi-GPU stays the `--gpu-scale` flag of `opentr.sh` | The Helm install legs (K8S-3) |

- **Home layout: three workers and beat, under names that exist.** The home overlay keeps three
  of the seven worker services and gives each the queues of the ones it absorbs. It adds no
  service name. That is what keeps every other overlay working (the image, credentials, mounts
  and GPU lines above land on the same names), and it keeps contract C11: `logs`, `restart`,
  container names and dashboards do not change.

  | Service kept | Queues in the home layout | Pool | Concurrency | Absorbs |
  |---|---|---|---|---|
  | `celery-worker` | `gpu` | threads | 1, unchanged: the one-at-a-time hand-off to the engine is kept | none |
  | `celery-cpu-worker` | `cpu`, `utility`, `voiceprint-upgrade`, `nlp`, `celery`, `embedding`, `redaction` | prefork | from the data file | `celery-nlp-worker`, `celery-embedding-worker`, `celery-redaction` |
  | `celery-download-worker` | `download`, `cloud-asr`, `engine` | prefork | from the data file | `celery-cloud-asr-worker` |
  | `celery-beat` | none | | its own container | none |

  Why these two absorb: `backup` and `watch` already mount their paths on exactly
  `celery-cpu-worker` and `celery-download-worker`, so the union of mounts holds in every
  shipped chain with no edit to another overlay. Queues are merged only where the pool type
  agrees today. Two cells of the table do not meet that rule and are FP-1's to settle before
  FP-2 starts: `redaction` (threads today, with `nice`) and `embedding` (concurrency 1 today).
  If FP-1 cannot show either is safe in the prefork worker, that service is simply not absorbed:
  it stays as it is, and the home layout has four workers.
- **Mechanism (D2):** one mode overlay, `deploy/compose/docker-compose.home.yml`, last in the
  chain. For each service kept it replaces `command` (queues, concurrency, the same
  `--hostname`) and adds the mounts, secrets and environment its absorbed services have and it
  lacks. For each absorbed service it sets `deploy.replicas: 0`. It edits no other compose file.
  The base file stays the `standard` layout, byte for byte.
- **Optional services:** Flower and docs get `deploy.replicas` from the data file in the same
  overlay (0 on `tiny`). No profile is added to the base file.
- **One data file:** `deploy/footprints.tsv`, one row per footprint. One reader:
  `scripts/lib/footprint.sh`, sourced by all the CLIs. It exports the row as environment
  variables before `docker compose` runs. The backend never reads the file (its build context is
  `backend/`, so the file is not in the image); what a container needs arrives as environment
  through compose.

  | Column | Meaning | Reaches compose as |
  |---|---|---|
  | `footprint` | `tiny`, `small`, `standard` | `OT_FOOTPRINT` |
  | `layout` | `home` or `split` | selects the overlay |
  | `cpu_worker_concurrency` | a number, or `cores` | `OT_HOME_CPU_CONCURRENCY` |
  | `io_worker_concurrency` | a number | `OT_HOME_IO_CONCURRENCY` |
  | `search_heap` | for example `1g` | `OPENSEARCH_JAVA_OPTS`, only when the user has not set it |
  | `engine_gpu_profile`, `engine_cpu_profile` | a file name under `engine/config/profiles/`, or empty | `OT_ENGINE_GPU_PROFILE`, `OT_ENGINE_CPU_PROFILE`, only when the user has not set them |
  | `flower`, `docs` | 0 or 1 | `OT_HOME_FLOWER_REPLICAS`, `OT_HOME_DOCS_REPLICAS` |
  | `min_ram_gb`, `min_vram_gb` | what `auto` compares against | read by the installer only |

  A value the user set in `.env` always wins over the row (C8). The defaults written in the
  overlay (`${OT_HOME_CPU_CONCURRENCY:-4}`) equal the `small` row, and a test keeps them equal.
- **Setting:** `OT_FOOTPRINT` in `.env` (basic tier, D5). The installer resolves `auto` once,
  from RAM, cores and GPU memory, and writes the name it chose.
- **Compatibility (C11):** an install with no `OT_FOOTPRINT` is `standard`. Nothing changes for
  it. An upgrade never sets the variable.
- **Refused combinations.** The home layout with `--gpu-scale`, with `DEMO_MODE=true`, or with a
  bench overlay is refused with exit 2 and the reason: those overlays set replicas on the same
  services.
- **Offline installs stay `standard` in this release.** `scripts/opentr-offline.sh` has its own
  fixed chain and does not read `OT_FOOTPRINT`. The footprints page says so.

**Bounded deep-dive (FP-1), with what decides each value:**

| Question | Measure or read | Decides |
|---|---|---|
| Pool and concurrency per queue | For each queue: its pool today, the pool-specific code in `backend/app/core/celery.py` and `celery_worker_lifecycle.py`, and whether its tasks are CPU-bound or waiting | Confirms or corrects the home table |
| `redaction` in the prefork worker | Latency of an interactive `cpu` task while a redaction job runs in the shared worker; what `PRELOAD_REDACTION_MODELS` does in a worker that also serves other queues | Absorb it, or keep `celery-redaction` |
| `embedding` at more than one process | What "one model loaded" protects now that embeddings come from the engine: read the tasks routed to `embedding` | Absorb it, or keep `celery-embedding-worker` |
| Memory per container | Idle and peak resident memory of each service during one transcription, on the standard layout | `min_ram_gb`; whether `tiny` fits 8 GB |
| Merged concurrency | Peak memory of the merged CPU worker at concurrency 2, 4 and the core count | `cpu_worker_concurrency` per footprint |
| Search on `tiny` | Search service memory at the smallest heap that passes the search tests | `search_heap`, or search off by default on `tiny` |
| Flower and docs at zero replicas | Whether the frontend and the nginx overlay start and serve with those two services absent | Whether `tiny` can turn them off, or needs a proxy change first |
| CPU-only transcription | The installer's `--cpu` path: which engine profile and model run, and the time for the scenario's test clip | The time bound of the `tiny` scenario; never a mock |
| Database connections | Pool size times processes for the home chain, with `test_db_connection_budget.py`'s arithmetic | The pool variables the overlay sets |

## Work items

Order: FP-1, then FP-2, then FP-4, then FP-5. All in phase 4, after JOB-3 and ENV-3. FP-2 also
waits for stop point S4 and for CTR-3 (plan 11): CTR-3 changes the golden compose output of
every chain by its digests, and FP-2 adds the home chains to the same golden test. FP-5 also
waits for DEP-6 (the criteria file).

| Shared file | Owner in phase 4, in this order |
|---|---|
| `release-manifest.txt` | FP-2 (its three new files), then FP-4 (its one new file) |
| `opentr.sh`, `opentranscribe.sh` | CTR-3 first (the image names in their `docker run` lines, plan 11), then FP-4 |
| `setup-opentranscribe.sh`, `scripts/lib/restart-services.sh` | FP-4 only |
| `deploy/compose/overlays.tsv` | FP-2 only |
| `scripts/release/65-rehearse.sh`, the `rehearse` block of `scripts/release/release-criteria.yaml`, the scenario list in `scripts/release/CLAUDE.md` | FP-5, then K8S-3 (plan 14), which starts after FP-5 has merged |
| `scripts/release-tests/test-fresh-install.sh` and `lib/` | FP-5 only |
| `docs-site/sidebars.ts` | The coordinator adds FP-5's one line at the merge (AUD-3 owns the file in phase 5) |
| The base compose file and every existing overlay | Not edited by this plan. CTR-3 edits their `image:` lines in the same phase, before FP-2 starts |
| `test_compose_config_golden.py` and its golden files | CTR-3 (digests), then FP-2 (the home chains) |

### FP-1 Measure and fix the table (R9)

- **Owns:** `docs/design/repo-hardening/inventory/footprints.md`. Read-only otherwise.
- **Steps:**
  1. Read the Celery and Compose pages above for the pinned versions
     (`backend/requirements.txt` for Celery). Cite them in the note.
  2. Answer the first three and the last question of the table by reading code. Name the file
     and the symbol for each answer.
  3. Hand the coordinator one measurement script, `inventory/footprints-measure.sh`: it takes a
     running stack's project name, runs one upload through the API, and writes one TSV row per
     service (idle and peak resident memory from `docker stats --no-stream`), then repeats the
     merged-worker and heap runs. The coordinator runs it once on a throwaway stack
     (`./opentr.sh start dev --fresh fp1 --port-offset <N>`) and removes the stack. FP-1 never
     starts a stack.
  4. Write the final home table and the final `deploy/footprints.tsv` rows into the note, every
     cell a number with the run or the code line it came from.
- **Checks and guard:** n/a, read-only. The phase-4 review verifies it (XL-3 ran in phase 1).
- **Done:** every question has an answer with evidence; the note holds the exact rows FP-2
  copies; the owner has seen the defaults (stop point S4).
- **Stop and report if:** `tiny` cannot fit 8 GB with search on. That is an owner choice.

### FP-2 Footprint data, the home overlay, merged workers (R9, R10)

- **Owns:** new `deploy/footprints.tsv`; new `scripts/lib/footprint.sh`; new
  `deploy/compose/docker-compose.home.yml`; its row in `deploy/compose/overlays.tsv`; the three
  rows for those files in `release-manifest.txt`; `backend/scripts/celery_pool_healthcheck.py`
  only if a merged worker needs a change there; the worker targets, rules and rule tests under
  `monitoring/prometheus/` [`deploy/monitoring/prometheus/`] and the dashboards that name a
  worker; `backend/tests/unit/test_db_connection_budget.py` (one added case); new
  `backend/tests/unit/tooling/test_footprints.py` and `test_home_overlay.py`; the home chains
  in `test_compose_config_golden.py`.
- **Steps:**
  1. Write the tests first and watch them fail (no overlay, no data file yet).
  2. Write `deploy/footprints.tsv` from FP-1's rows: a header line, tab-separated, one row per
     footprint, `#` comments allowed.
  3. Write `scripts/lib/footprint.sh`: `footprint_names`, `footprint_value <name> <column>`,
     `footprint_layout <name>`, `footprint_export <name>` (exports the variables of the design
     table; never overrides one that is already set), `footprint_overlay_args <name>` (prints
     `-f deploy/compose/docker-compose.home.yml` for a home layout, nothing otherwise). An
     unknown name or a missing file returns 2 with a message. No Bash 4 feature: the installed
     manager runs on Bash 3.2.
  4. Write the overlay. For each service kept: the new `command`, copied from the base file
     with only `-Q` and `--concurrency` changed; `--hostname` and `--max-tasks-per-child` as in
     the base file. Then the mounts, secrets and environment the union test names. For each
     absorbed service and for Flower and docs: `deploy.replicas`.
  5. Environment conflicts: where an absorbed service sets a name to another value than the
     service that absorbs it, FP-1's note decides the value. Each such line carries its reason
     as a comment.
  6. Monitoring: an alert that fires because a worker target is absent must not fire for an
     absorbed service. Key it on a queue with no consumer, not on a job name, and add a home
     case to the rule tests.
  7. Add the table row (`kind` mode, shipped) and the manifest rows in the same commit, or
     `test_overlay_table.py` fails.
- **Checks:** `bash -n` and `shellcheck` on the library; the new tests; the golden config test
  (needs Docker, no running stack) for `prod + home`, `prod + lite + home`,
  `prod + gpu + engine-gpu + home`, `prod + backup + home` and `dev + home`, and unchanged
  output for every chain that existed; `scripts/check-prometheus-rules.sh` (the rule tests).
- **Guard (each watched failing first):**
  - **Queue coverage:** in every home chain the `-Q` lists of the services with replicas above
    zero together equal `CeleryQueues.ALL`, each queue exactly once. Plant: drop `nlp` from the
    overlay.
  - **Union:** for every home chain, the resolved mounts, secrets and environment names of each
    service kept include those of every service it absorbs in the same chain without the
    overlay. Plant: remove the scratch mount.
  - **Data file:** every row has every column; overlay defaults equal the `small` row; every
    profile name is a file under `engine/config/profiles/`.
  - **Connections:** the home chain fits `max_connections`.
  - **`standard` untouched:** the golden output of every chain that existed is byte-equal.
- **Done:** the five home chains resolve; the guards pass; nothing in the base file or another
  overlay changed. Row C11.
- **Stop and report if:** the union test needs a line in another overlay. That file is not
  owned here.

### FP-4 Installer, `footprint` and `doctor` (R1, R9, R10)

- **Owns:** `get_compose_files`, the dispatcher and the help text of `opentranscribe.sh`; the
  flag parser, the `.env` writer and the hardware probe of `setup-opentranscribe.sh`; the chain
  builder and dispatcher lines of `opentr.sh`; new `scripts/cli/footprint.sh` and
  `scripts/cli/doctor.sh` (the `opentr.sh` command modules); new `scripts/lib/doctor.sh` (the
  shared checks, sourced by both CLIs) and its row in `release-manifest.txt`;
  `scripts/lib/restart-services.sh`; `scripts/validate-deployments.sh` (the footprint rows);
  the C2 and C3 snapshots under `backend/tests/unit/snapshots/contracts/`; new
  `backend/tests/unit/tooling/test_footprint_cli.py` and `test_doctor.py`. Runs after ENV-3,
  FP-2 and CTR-3 have merged.
- **Steps:**
  1. Tests first, on the manager stub that `test_manager_layout_migration.py` uses.
  2. **Selection.** Both CLIs read `OT_FOOTPRINT` (the shell, then `.env`; empty means
     `standard`), call `footprint_export`, and append `footprint_overlay_args` after every other
     overlay and before `OPENTRANSCRIBE_EXTRA_COMPOSE_FILES`. `start`, `stop`, `restart`,
     `status`, `logs` and `compose-files` resolve the same chain. The refused combinations exit
     2 before anything starts.
  3. **Installer.** `--footprint auto|tiny|small|standard` and `OPENTRANSCRIBE_FOOTPRINT`.
     `auto` (the default on a fresh install only, O7) picks the largest footprint whose
     `min_ram_gb` and `min_vram_gb` the host meets, prints the choice and why, and writes
     `OT_FOOTPRINT=<name>`. A re-run over an existing `.env` keeps what is there, and writes
     nothing when the name is absent. The installer embeds no copy of the data file: it
     downloads the manifest first and reads the shipped one.
  4. **`footprint`.** Prints the active name and its row. `footprint set <name>` checks the
     name, refuses while any job is queued or running (ask the API; refuse when the API cannot
     answer), backs up `.env` to `backups/`, rewrites the one line, and restarts through the
     manager's own restart path.
  5. **`doctor`.** Checks, each with one printed fix: Docker and Compose versions (2.24.0),
     GPU and driver, free disk, ports in use, the model cache, service health through
     `/health/ready`, the active footprint against the host, the manifest closure (every
     manifest path exists). Non-zero exit on a failed check. Read-only: it changes nothing.
  6. `restart_backend_services` skips a service whose replicas are zero in the active chain,
     and `logs <absorbed service>` prints which service runs its queues in the home layout.
  7. Measure how many processes one fresh install starts (`strace -f -c -e trace=execve`, or
     the shell's own trace) in the fresh-install scenario; record it in the rehearsal report.
     Add a ceiling test only if the count is more than twice the commands the installer needs
     by design. The ceiling may then only go down.
- **Checks:** the unit tests with stubbed hardware probes and a stubbed `docker`; `shellcheck`;
  `scripts/validate-deployments.sh --json` (resolves chains, starts nothing). The scenario runs
  are pending the full test run.
- **Guard:** the C2 and C3 snapshots gain the new flag, variable and subcommands, and lose
  nothing; `test_install_closure.py` (UPG-1) covers `scripts/lib/footprint.sh` and
  `scripts/lib/doctor.sh`; a test that both CLIs print the same chain for the same `.env`.
  Plants: remove the manifest row; make `auto` write a name on an upgrade.
- **Done:** both CLIs give the same answers; an install with no `OT_FOOTPRINT` resolves the
  chain it resolved before, byte for byte. Rows C2, C3, C9, C11.
- **Stop and report if:** a change is needed in the update or migration path of the manager
  (UPG-2's code).

### FP-5 Prove each footprint (R9, R6)

- **Owns:** `scripts/release-tests/test-fresh-install.sh` (a `--footprint` option) and one new
  module `scripts/release-tests/lib/footprint-row.sh`; the footprint criteria in
  `scripts/release/release-criteria.yaml` and the calls that record them in
  `scripts/release/65-rehearse.sh`, and the scenario list in `scripts/release/CLAUDE.md`; new
  `docs-site/docs/operations/footprints.md` and its
  generator `scripts/build/generate-footprints-page.py`; new
  `backend/tests/unit/tooling/test_footprint_rows.py`. Starts after FP-4 and DEP-6 have merged.
- **Steps:**
  1. The scenario takes `--footprint <name>` and passes it to the installer. `tiny` runs with
     `TEST_USE_GPU=false`. The new code goes in the `lib/` module: the scenario file is near
     the size cap.
  2. After the upload completes, the module writes one record: footprint, containers running,
     idle memory, time for the test clip, the commit. Records live in the scenario's report
     folder and are copied to `docs-site/docs/operations/_generated/footprints.tsv`.
  3. The rehearsal runs Scenario A three times, once per footprint, reusing the images and the
     model cache it already has. Each run has its own criterion (`footprint-tiny`,
     `footprint-small`, `footprint-standard`), declared in the criteria file and recorded by the
     stage in the same commit: the criteria library exits 2 on a mismatch in either direction.
  4. The generator writes the page's table from the records and the data file. `--check` fails
     on a difference. The page is at most 200 lines: who each footprint is for, how to choose,
     how to change, the measured table, the offline note.
  5. Hand the coordinator the hook stanza (`footprints-page-current`) and the sidebar line.
- **Checks:** the unit test with fixture records; the generator's `--check`; `shellcheck`. One
  development run of the home chain on a throwaway stack is the coordinator's, at the phase
  exit. The measured rows come from the release round, once.
- **Guard:** the rehearsal fails when a footprint has no record for the commit under test;
  `test_footprint_rows.py` fails when the page names a footprint the data file lacks. Plant:
  delete one record.
- **Done:** `tiny` runs end to end in 8 GB; each of the three footprints has a measured row
  for the release; `standard` passes the full gate unchanged; `scale` is covered by the Helm
  legs.

## Depends on

Plan 07 (queue map), plan 04 (compose layout, the overlay table, settings tiers, the installer),
plan 11 (images).
