# 07 Background jobs (Celery)

- Status: planned
- Requirements: R2, R9, R10, R13, R14, R15, R17 ([list](00-requirements.md))
- Depends on: 02
- Work items: JOB-1, JOB-2, JOB-3, JOB-4, JOB-5

Issue #1402. Hands the queue map to [plan 05](05-deployment-footprints.md) and
[plan 14](14-kubernetes-helm-chart.md).

Sources: the Celery user guide (<https://docs.celeryq.dev/en/stable/userguide/>): tasks (retry, `acks_late`,
idempotency), routing, workers (one pool and one concurrency per worker), optimizing (prefetch).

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
| `CLAUDE.md` guide | `backend/app/tasks/CLAUDE.md`, 395 lines, including the session-lifetime rule |
| Layout | 90 files directly in `tasks/`; the standard is `tasks/<domain>/` ([L1](00-layout-standards.md)) |
| Baseline entries under `tasks/` | `sql_layer` 73, `query_bounds` 2, `docstrings` 88 |

The media pipeline moved to the Rust engine. The Python job layer grew around the old pipeline,
so orchestration and recovery tasks may now be dead or duplicated.

## Work items

### JOB-1 Inventory and classification (R2)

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
  5. Tasks with no caller or no test, for the usage guard of XL-G.
  6. A ledger row for every path under `backend/app/tasks`: `keep`, its domain folder, or
     `DELETE` (L5), using BE-1's domain list.
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** every task has a class and evidence.

### JOB-2 One task policy (R2)

- **Owns:** `backend/app/core/celery.py`, `backend/app/core/task_config.py`, a new base task
  module; decorator lines across `backend/app/tasks/`.
- **Steps:** define two or three named policies (short, long, external-call) with retry, backoff,
  acks and time limits; move each task to a policy; a task that needs different values says why
  in one line. Give every task an explicit `name=` equal to its registered name (BE-6 did this
  in phase 2 for the modules it moved); the task-name snapshot must stay equal.
- **Checks:** unit tests of the policies; `audit-session-lifetime`.
- **Guard:** a test over the registered task table: every task has a named policy or a recorded
  exception; the exception list only shrinks.
- **Done:** per-task settings appear only in the exception list.

### JOB-3 Delete dead tasks; the queue map (R2, R9, R10)

- **Owns:** the modules JOB-1 classed delete or merge, with their routes, beat entries, endpoints
  and tests; a generated queue-map page in the developer guide, its generator and hook; the
  recovery test. Runs after JOB-2.
- **Steps:**
  1. Delete in groups by area; remove the route, the schedule and the caller in the same commit;
     a merged pair keeps one name.
  2. A migration task stays while any supported upgrade source predates it, with that release
     written beside it.
  3. Generate the queue-map page from `celery_routing.py`: queue, tasks, pool type and
     concurrency constraint, which worker consumes it per footprint, longest task.
  4. Add a test that a job interrupted by a worker restart completes.
  5. Give each task in the usage baseline a caller and a test, or delete it.
- **Checks:** the route validation test; `guard-vulture`; unit collection; generator `--check`.
  The recovery test is pending the full test run.
- **Guard:** a ratchet on the registered task count; hook `queue-map-current`; a test that every
  queue has exactly one consumer in each compose layout; the task-usage baseline.
- **Done:** JOB-1's delete and merge rows are done; the task-usage baseline is empty; plan 05
  reads the worker split from the page.

### JOB-4 SQL placement in tasks (R2, R15)

Phase 3b, beside BE-9a to BE-9c (plan 06), which own the other trees.

- **Owns:** the modules under `backend/app/tasks` listed in the `sql_layer` (73 entries) and
  `query_bounds` (2) baselines, and the repository modules they call.
- **Steps:** as BE-9: move each statement into the domain's repository module, behaviour
  unchanged; bound each read. Keep the session-lifetime rule: `audit-session-lifetime` must
  pass after each group.
- **Checks:** the unit tests of the touched tasks; `guard-sql-layer`; `audit-session-lifetime`.
- **Guard:** the two baselines.
- **Done:** no `tasks/` entry is left in either baseline.

### JOB-5 Typing, docstrings and suppressions in tasks (R15, R16)

Phase 3c, beside BE-8a to BE-8d, with the same steps for the `tasks` tree: the two strict mypy
options, the 88 docstring entries, SUP-1's verdicts.

- **Owns:** the Python files under `backend/app/tasks`.
- **Checks:** `mypy`; the unit tests of the tree; `audit-session-lifetime`.
- **Guard:** the docstring and suppression-count baselines.
- **Done:** no `tasks/` entry is left in `docstrings.txt` or the suppression counts.

## Depends on

Plan 02. Runs beside plan 06: different directories. The task modules are moved by BE-6 in
phase 2. Plan 09 instruments tasks after JOB-2.
