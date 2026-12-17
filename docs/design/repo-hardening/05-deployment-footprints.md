# 05 Deployment footprints

- Status: planned
- Requirements: R9, R10, R14 ([list](00-requirements.md))
- Depends on: 04, 07, 11
- Work items: FP-1, FP-2, FP-4, FP-5

Issue #1403. Decisions: [D2, D5, D10](00-structural-decisions.md). Contracts:
[C2, C3, C11](README.md#upgrade-and-compatibility).

Sources: the Celery workers guide (one pool and one concurrency per worker; `-Q`, `--hostname`,
`--max-tasks-per-child`: <https://docs.celeryq.dev/en/stable/userguide/workers.html>); the
optimizing guide on prefetch
(<https://docs.celeryq.dev/en/stable/userguide/optimizing.html#prefetch-limits>); periodic tasks
(beat is not embedded in a worker in production:
<https://docs.celeryq.dev/en/stable/userguide/periodic-tasks.html>); Compose profiles and
`deploy.resources` (<https://docs.docker.com/reference/compose-file/deploy/#resources>).

## Goal

A homelab user picks a size that fits the machine, from a laptop to a GPU workstation, and gets a
small, quiet stack that still uses every core and the GPU. The same code scales out in separate
containers for larger deployments.

## Measured

- The base compose file defines 21 services: 4 data services, 2 one-shots, the API, the engine,
  the frontend, docs, Flower, an internal RPC service, and **9 Celery containers**: 7 workers,
  one profile-gated scaled GPU worker, and beat.
- The 7 workers differ in pool and concurrency, not only in queues:

  | Queues | Pool | Concurrency | Note |
  |---|---|---|---|
  | `gpu` | threads | 1 | The concurrency is how many jobs are handed to the engine at once |
  | `cpu`, `utility`, `voiceprint-upgrade` | prefork | 8 | |
  | `nlp`, `celery` | prefork | 4 | |
  | `embedding` | prefork | 1 | |
  | `redaction` | threads | 2 | Runs under `nice` |
  | `cloud-asr`, `engine` | prefork | 16 | Mostly waiting on a network stream |
  | `download` | prefork | 5 | Mostly waiting on the network |

- The queue list and routes are code: `backend/app/core/celery_routing.py`. A start-up check
  validates routes.
- Existing sizing dials: the engine VRAM profiles under `engine/config/profiles/`, and the
  `gpu-scale` profile.

Prior art for the pattern: one table of values per footprint; merged workers each with their own
`--hostname`, or the health check probes a node that does not exist; a merged worker holds the
union of the secrets and mounts of the workers it replaces, a trade to state openly.

## Design

| Footprint | Who | Layout |
|---|---|---|
| `tiny` | Laptop, CPU only or a small GPU | Home layout; optional services off |
| `small` | One consumer GPU | Home layout |
| `standard` | Workstation or server | Today's layout: one container per queue |
| `scale` | Operator | One container per queue, replicas; also the Helm chart (plan 14) |

- **Home layout: three workers and beat replace the seven.** One Celery worker has one pool and
  one concurrency for all its queues, so queues are merged only where those agree.

  | Worker | Queues | Pool | Concurrency |
  |---|---|---|---|
  | `worker-gpu` | `gpu` | threads | 1, unchanged: the one-at-a-time hand-off to the engine is kept |
  | `worker` | `cpu`, `utility`, `voiceprint-upgrade`, `nlp`, `celery`, `embedding`, `redaction` | prefork | the number of cores |
  | `worker-io` | `cloud-asr`, `engine`, `download` | threads | from the table |
  | beat | | | its own container |

  All use `--prefetch-multiplier=1`. Whether `redaction` can share the prefork worker without its
  `nice` level is one of FP-1's measurements.
- **Mechanism (D2):** one mode overlay, `deploy/compose/docker-compose.home.yml`. It adds the
  merged workers and puts the seven split workers in a profile that is not started. The base
  file stays the `standard` layout.
- **Optional services on home footprints:** Flower and the docs container get a profile and are
  off on `tiny`. Search memory and the engine VRAM profile come from the table.
- **One data file:** `deploy/footprints.tsv` holds every value per footprint. The CLIs and the
  backend both read it; there is no second copy to keep equal.
- **Setting:** `OT_FOOTPRINT` in `.env` (basic tier, D5). `auto` on a fresh install picks from
  RAM, cores and GPU memory.
- **Compatibility (C11):** an existing install has no `OT_FOOTPRINT`, which means `standard`.
  Nothing changes for it.

**Bounded deep-dive (FP-1), with what decides each value:**

| Question | Measure | Decides |
|---|---|---|
| Pool and concurrency per queue | For each queue: its pool type today, why, and whether its tasks are CPU-bound or waiting | Which queues may share a worker; confirms or corrects the table above |
| Memory per container | Idle and peak resident memory of each service during one transcription, on the standard layout | Memory limits; whether `tiny` fits 8 GB |
| Merged concurrency | Peak memory of `worker` at concurrency 2, 4 and cores | The table's concurrency per footprint |
| Redaction priority | Latency of an interactive task while a redaction job runs in the shared worker | Share the worker, or keep a fourth one |
| Search on `tiny` | Search service memory at the smallest heap that passes the search tests | Heap value, or search off by default on `tiny` |

## Work items

Order: FP-1 → FP-2 → FP-4 → FP-5. All in phase 4, after JOB-3 and ENV-3.

### FP-1 Measure and fix the table (R9)

- **Owns:** `inventory/footprints.md`.
- **Steps:** read the Celery and Compose pages above; take the five measurements from one run on
  a throwaway stack; write the table with a measured value in every cell.
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** every cell is a number with its source run.

### FP-2 Footprint data, home overlay, merged workers (R9, R10)

- **Owns:** `deploy/footprints.tsv` and its two readers (a shell function in `scripts/lib/`, a
  Python module in the backend); `deploy/compose/docker-compose.home.yml`; the profile lines of
  Flower and docs in the base file; the overlay table row;
  `backend/scripts/celery_pool_healthcheck.py`; dashboards that name workers.
- **Steps:**
  1. Write the data file and both readers.
  2. Write the overlay from the command line, environment, mounts, health check and stop grace
     period of each worker it replaces (read from the base file).
  3. Give each merged worker its own hostname and make the health check address it.
  4. Find every place that names a worker container (CLI `logs` and `restart` targets,
     dashboards, orphan checks) and make it read the active layout.
  5. Add the home chains to the golden config matrix.
- **Checks:** unit tests for the readers and the health check; the golden config test (the
  `standard` chain is unchanged).
- **Guard:** a test that the merged workers' queue lists together equal `CeleryQueues.ALL`, each
  queue once; a test that every worker name the CLI uses exists in the active layout.
- **Done:** the `home` chain resolves; `standard` is identical to before; `logs` and `restart`
  work on both layouts. Row C11.

### FP-4 Installer, `footprint` and `doctor` (R1, R9, R10)

- **Owns:** the footprint and doctor parts of `setup-opentranscribe.sh`, `opentranscribe.sh` and
  `opentr.sh`; `scripts/cli/footprint.sh`, `scripts/cli/doctor.sh`; the manifest rows for the
  home overlay and the data file. Runs after ENV-3, which also edits the installer.
- **Steps:**
  1. `--footprint auto|tiny|small|standard` in the installer; a re-run keeps the installed value.
  2. `footprint` prints the active one and its values; `footprint set <name>` rewrites the one
     line after a backup and restarts; refused while a job is running.
  3. `doctor` checks Docker and Compose versions, GPU and driver, free disk, ports in use, the
     model cache, service health (through `/health/ready`) and the active footprint; one fix
     per failed check; non-zero exit on a failure.
  4. Measure how many processes one fresh install starts (`strace -f -c -e trace=execve`, or
     the shell's own trace, in the fresh-install scenario). Record it in the rehearsal report.
     Add a ceiling test only if the count shows waste: more than twice the count of commands
     the installer needs by design. The ceiling may then only go down.
- **Checks:** unit tests with stubbed hardware probes and commands.
- **Guard:** the C2 and C3 snapshots gain the new flag and subcommands; nothing is removed.
- **Done:** both CLIs give the same answers. Rows C2, C3, C9.

### FP-5 Prove each footprint (R9, R6)

- **Owns:** a footprint parameter in `scripts/release-tests/test-fresh-install.sh`; the docs page
  `operations/footprints.md`.
- **Steps:** the fresh-install scenario takes a footprint (`tiny` CPU-only with mock ASR; `small`
  and `standard` on a GPU); it records containers, idle memory and speed; the page's table is
  generated from those records.
- **Checks:** the golden config test for each footprint chain; one development run of the `home`
  chain on a throwaway stack. The measured rows come from the release rehearsal, once.
- **Guard:** the rehearsal fails when a footprint has no measured row for the release.
- **Done:** `tiny` runs end to end in 8 GB; each footprint has a measured row; `standard` passes
  the full gate unchanged.

## Depends on

Plan 07 (queue map), plan 04 (compose layout, settings tiers, installer), plan 11 (images).
