# 05 Deployment footprints

- Status: planned
- Requirements: R9, R10 ([list](00-requirements.md))
- Depends on: 04, 07, 11
- Lanes: FP-1, FP-2, FP-3, FP-4, FP-5

Issue #1403. Decisions: [D2, D5, D10](00-structural-decisions.md). Contracts:
[C11, C4, C10](README.md#upgrade-and-compatibility).

## Goal

A homelab user picks a size that fits the machine, from a laptop to a GPU workstation, and gets a
small, quiet stack that still uses every core and the GPU. The same code scales out in separate
containers for larger deployments.

## Measured

- The base compose file defines 21 services: 4 data services, 2 one-shots, the API, the engine,
  the frontend, docs, Flower, an internal RPC service, and **9 Celery containers**: 7 workers,
  one profile-gated scaled GPU worker, and beat.
- The 7 workers consume the queues `gpu`; `download`; `cpu,utility,voiceprint-upgrade`;
  `redaction`; `cloud-asr,engine`; `nlp,celery`; `embedding`. Each has its own concurrency,
  recycle and pool settings on its command line.
- The queue list and routes are code: `backend/app/core/celery_routing.py`. A start-up check
  validates routes.
- Existing sizing dials: the engine VRAM profiles under `engine/config/profiles/`, and the
  `gpu-scale` profile.

Prior art: a sibling project of the same owner ships four footprints from one table. Its home
layout merges all single-queue workers into two, moves the split workers into a profile that does
not start, and keeps beat separate. The lessons reused here: one table of values with a Python
twin kept equal by a test; each merged worker needs its own `--hostname` or its health check
probes a node that does not exist; a merged worker holds the union of the secrets and mounts of
the workers it replaces, which is a trade to state openly.

## Design

| Footprint | Who | Layout |
|---|---|---|
| `tiny` | Laptop, CPU only or a small GPU | Home layout; optional services off |
| `small` | One consumer GPU | Home layout |
| `standard` | Workstation or server | Today's layout: one container per queue |
| `scale` | Operator | One container per queue, replicas; also the Helm chart (plan 14) |

- **Home layout:** two merged workers replace the seven. `worker` takes the long queues
  (`gpu`, `cpu`, `utility`, `voiceprint-upgrade`, `download`, `redaction`, `embedding`, `nlp`,
  `celery`); `worker-fast` takes the short, latency-sensitive ones (`cloud-asr`, `engine`). This
  split is a proposal: FP-1 fixes it from the queue map of plan 07. Both use `--prefetch-multiplier=1`. Beat
  stays its own container.
- **Mechanism (D2):** one mode overlay, `deploy/compose/docker-compose.home.yml`. It adds the two
  merged workers and puts the seven split workers in a profile that is not started. The base file
  stays the `standard` layout.
- **Optional services on home footprints:** Flower and the docs container get a profile and are
  off on `tiny`. Search memory and the engine VRAM profile come from the table.
- **One table:** `scripts/lib/footprint.sh` holds every value per footprint. A Python twin serves
  the backend. A test keeps them equal.
- **Setting:** `OT_FOOTPRINT` in `.env` (basic tier, D5). `auto` on a fresh install picks from
  RAM, cores and GPU memory.
- **Compatibility (C11):** an existing install has no `OT_FOOTPRINT`, which means `standard`.
  Nothing changes for it. Service names, volumes and data paths of `standard` do not change.

**Bounded deep-dive (FP-1), with what decides each value:**

| Question | Measure | Decides |
|---|---|---|
| Memory per container | Idle and peak resident memory of each service during one transcription, on the standard layout | Memory limits; whether `tiny` fits 8 GB |
| Merged concurrency | Peak memory of one merged worker at concurrency 1, 2, 3 | The table's concurrency values |
| Worker split | For each queue: longest task and whether a user waits on it | Which queues go to `worker-fast` |
| Search on `tiny` | Search service memory at the smallest heap that passes the search tests | Heap value, or search off by default on `tiny` |

## Lanes

Order: FP-1 → FP-2 → FP-3 → FP-4 → FP-5. All in phase 4, after JOB-4 and ENV-3.

### FP-1 Measure and fix the table (Opus, high; R9)

- **Owns:** `inventory/footprints.md`.
- **Steps:** read the Celery docs on workers, optimizing (prefetch) and periodic tasks, and the
  Compose pages on profiles and `deploy.resources`; take the four measurements above from a run
  the coordinator makes on a throwaway stack; write the table with a measured value in every cell.
- **Done:** every cell is a number with its source run.

### FP-2 Footprint table and home overlay (Sonnet, medium; R9, R10)

- **Owns:** `scripts/lib/footprint.sh`, its Python twin, `deploy/compose/docker-compose.home.yml`,
  profile lines of Flower and docs in the base file, the overlay table row.
- **Steps:** write the table and twin with a parity test; write the overlay from the command
  line, environment, mounts, health check and stop grace period of each worker it replaces (read
  from the base file, not from memory); add the rows to the golden config matrix.
- **Checks:** parity test; golden config test (the `standard` chain is unchanged).
- **Guard:** parity test; a test that the merged workers' queue lists together equal
  `CeleryQueues.ALL`, each queue once.
- **Done:** the `home` chain resolves; `standard` is identical to before. Row C11.

### FP-3 Merged workers behave (Sonnet, medium; R9)

- **Owns:** `backend/scripts/celery_pool_healthcheck.py`, worker health and recycling tests,
  monitoring dashboards that name workers.
- **Steps:** give each merged worker its own hostname and make the health check address it; check
  every place that names a worker container (CLI `logs` and `restart` targets, dashboards,
  orphan checks) and make it footprint-aware.
- **Checks:** unit tests for the health check; the recovery-after-restart test of plan 07.
- **Guard:** a test that every worker name used by the CLI exists in the active layout.
- **Done:** `logs` and `restart` work on both layouts.

### FP-4 Installer and `footprint` command (Sonnet, medium; R9, R10)

- **Owns:** the footprint parts of `setup-opentranscribe.sh` and `opentranscribe.sh`,
  `scripts/cli/footprint.sh`, the manifest row for the home overlay.
- **Steps:** `--footprint auto|tiny|small|standard` in the installer; `footprint` prints the
  active one and its values; `footprint set <name>` rewrites the one line after a backup and
  restarts; refused while a job is running. `doctor` reports it.
- **Checks:** installer unit tests with stubbed hardware probes.
- **Guard:** the C2 and C3 snapshots gain the new flag and subcommand; nothing is removed.
- **Done:** a re-run of the installer keeps the installed value. Rows C2, C3, C9.

### FP-5 Prove each footprint (Sonnet, medium; R9)

- **Owns:** a footprint parameter in `scripts/release-tests/test-fresh-install.sh`, the docs page
  `operations/footprints.md`.
- **Steps:** Scenario A runs once per footprint (`tiny` CPU-only with mock ASR; `small` and
  `standard` on a GPU); record containers, idle memory and speed; publish the table.
- **Guard:** the rehearsal fails when a footprint has no measured row for the release.
- **Done:** `tiny` runs end to end in 8 GB; each footprint has a measured row; `standard` passes
  the full gate unchanged.

## Depends on

Plan 07 (queue map), plan 04 (compose layout, settings tiers, installer), plan 11 (images).
