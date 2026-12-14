# 07 Background jobs (Celery)

- Status: planned
- Requirements: R2, R9 ([list](00-requirements.md))
- Depends on: 02
- Lanes: JOB-1, JOB-2, JOB-3, JOB-4

Issue #1402. Hands the queue map to [plan 05](05-deployment-footprints.md) and
[plan 14](14-kubernetes-helm-chart.md).

## Goal

A small, documented set of queues and tasks. Every task retries the same way and is safe to run
twice. That set is what the home footprint merges workers on.

## Measured

| What | Count |
|---|---|
| `backend/app/tasks` | 119 Python files, 30.6K lines; 148 task decorators across `backend/app` |
| Queues | Defined once in `backend/app/core/celery_routing.py` (`CeleryQueues.ALL`, `TASK_ROUTES`, 143 route lines); a start-up check validates routes |
| Retry and time-limit settings | 128 occurrences in 43 files: set per task, not by one policy |
| Likely one-off migration tasks | 10 modules (embedding, speaker, thumbnail and playback migrations, a tenant backfill, the voiceprint upgrade) |
| Agent doc | `backend/app/tasks/CLAUDE.md`, 395 lines, including the session-lifetime rule |

The media pipeline moved to the Rust engine. The Python job layer grew around the old pipeline,
so orchestration and recovery tasks may now be dead or duplicated.

## Lanes

### JOB-1 Inventory and classification (Opus, high, read-only; phase 1; R2)

- **Owns:** `inventory/jobs.tsv`.
- **Steps:**
  1. Read the Celery docs for the pinned version: tasks (idempotency, `acks_late`,
     `autoretry_for`, `retry_backoff`, time limits), routing, workers, canvas, periodic tasks,
     optimizing.
  2. Build the table from the registered task table (import the app; do not parse decorators):
     name, module, queue, trigger (API, beat, chain, recovery), callers, retry and limit
     settings, idempotent or not and why.
  3. Classify each: keep; merge; delete (dead, or a migration every supported upgrade source has
     already run); still needed for upgrades.
  4. A migration task is "still needed" while any release the upgrade rehearsal derives as a
     source predates it. Name that release.
- **Done:** every task has a class and evidence.

### JOB-2 One task policy (Sonnet, medium; phase 3; R2)

- **Owns:** `backend/app/core/celery.py`, `backend/app/core/task_config.py`, a new base task
  module; decorator lines across `backend/app/tasks/`.
- **Steps:** define two or three named policies (short, long, external-call) with retry, backoff,
  acks and time limits; move each task to a policy; a task that needs different values says why
  in one line.
- **Checks:** unit tests of the policies; `audit-session-lifetime`.
- **Guard:** a test over the registered task table: every task has a named policy or a recorded
  exception; the exception list only shrinks.
- **Done:** per-task settings appear only in the exception list.

### JOB-3 Delete dead and finished tasks (Sonnet, medium; phase 3, after JOB-2; R2, R10)

- **Owns:** the modules JOB-1 classed delete or merge; their routes, beat entries, endpoints and
  tests.
- **Steps:** delete in groups by area; remove the route, the schedule and the caller in the same
  commit; a merged pair keeps one name and the other is removed everywhere.
- **Checks:** the route validation test; `guard-vulture`; unit collection.
- **Guard:** a ratchet on the registered task count.
- **Done:** JOB-1's delete and merge rows are done. A task still needed for upgrades stays, with
  the release that frees it written beside it.

### JOB-4 Queue map and recovery proof (Sonnet, medium; phase 3, after JOB-3; R2, R9)

- **Owns:** a generated queue-map page in the developer guide, its generator and hook, the
  recovery test.
- **Steps:** generate the page from `celery_routing.py`: queue, tasks, which worker consumes it
  per footprint, longest task; add a test that a job interrupted by a worker restart completes.
- **Checks:** generator `--check`; the recovery test is pending the wave (needs the stack).
- **Guard:** hook `queue-map-current`; a test that every queue has exactly one consumer in each
  compose layout.
- **Done:** plan 05 reads the worker split from the page.

## Depends on

Plan 02. Runs beside plan 06: different directories. Plan 09 instruments tasks after JOB-2.
