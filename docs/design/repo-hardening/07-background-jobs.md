# 07 Background jobs (Celery)

- Status: in progress. Phase 1 done: JOB-1 (`inventory/jobs.tsv`,
  `inventory/move-map.tasks.tsv`), verified by XL-3
- Requirements: R2, R9, R10, R13, R14, R15, R17 ([list](00-requirements.md))
- Depends on: 02
- Work items: JOB-1, JOB-2, JOB-3, JOB-4, JOB-5

Issue #1402. Hands the queue map to [plan 05](05-deployment-footprints.md) and
[plan 14](14-kubernetes-helm-chart.md).

Sources: the Celery user guide (<https://docs.celeryq.dev/en/stable/userguide/>): tasks
(<https://docs.celeryq.dev/en/stable/userguide/tasks.html>: names, retry, `acks_late`,
idempotency, custom task classes), calling tasks by name
(<https://docs.celeryq.dev/en/stable/userguide/calling.html>), routing, workers (one pool and
one concurrency per worker), periodic tasks, optimizing (prefetch).

## Goal

A small, documented set of queues and tasks. Every task retries the same way, and every task
that is acknowledged late is safe to run twice. That set is what the home footprint merges
workers on.

## What this plan owns

`backend/app/tasks/` and the five Celery wiring modules under `backend/app/core/`: `celery.py`
(the app and its `include=` list), `celery_beat.py` (the schedule), `celery_routing.py`
(`TASK_ROUTES`), `queues.py`, `task_config.py`. Plan 06 owns the rest of `backend/app` and does
not edit these in phase 3.

## Measured

Re-measured 2026-12-17 at 874949b7d (`ast` over the decorators; no worker was started).

| What | Count |
|---|---|
| `backend/app/tasks` | 119 Python files, 30.6K lines |
| Task functions | 143, all under `tasks/`. **Every one has an explicit `name=`** (for example `watch_source.scan_all`); none takes its name from its module path |
| Registration | `core/celery.py` lists the task modules by dotted path in `include=`. A module missing from the list is not imported, so its tasks are not registered |
| Routes | 143 registered tasks = 142 routed + 1 allowlisted (`transcription.gpu_transcribe` in `INTENTIONALLY_UNROUTED_TASKS`); `test_task_routes_complete.py` fails on a task with neither. 11 queues in `core/queues.py` |
| Schedule | 37 entries in `core/celery_beat.py` |
| Retry and time-limit options on decorators | Set per task: `max_retries` 42, `acks_late` 16, `reject_on_worker_lost` 14, `default_retry_delay` 13, `retry_backoff` 13, `autoretry_for` 10, `soft_time_limit` 10, `time_limit` 9, `retry_backoff_max` 8, `retry_jitter` 6. No task uses a shared base class |
| Likely one-off migration tasks | 8 modules and one package by name (`*migration*`, `*backfill*`, `voiceprint_upgrade/`: embedding, speaker, thumbnail and playback migrations, a tenant backfill, the voiceprint upgrade); JOB-1 confirms |
| Leftovers | `tasks/speaker_tasks.py`, a re-export module "for legacy imports", still in `include=` |
| `CLAUDE.md` guide | `backend/app/tasks/CLAUDE.md`, 395 lines, including the session-lifetime rule |
| Layout | 88 modules directly in `tasks/`; the standard is `tasks/<domain>/` ([L1](00-layout-standards.md)) |
| Layering edges that name task modules | 16 planned for removal (`tasks -> api` 8, `services -> tasks` 8), fixed by BE-2; 33 kept as a function-level import to send a task |
| Baseline entries under `tasks/` | `sql_layer` 73 entries (200 sites), `query_bounds` 2 entries (4 unbounded reads), `docstrings` 88 entries (138 findings) |

The media pipeline moved to the Rust engine. The Python job layer grew around the old pipeline,
so orchestration and recovery tasks may now be dead or duplicated.

## Names, moves and messages in flight

A queued message, a route and a schedule entry find a task by its registered name. Three rules
follow, and one test guards them all (the task snapshot test, added by BE-6 in phase 2 before
any task module moves: name, queue and schedule keys of every registered task).

1. **A module move changes no name**, because every name is explicit. What a move can break is
   registration: BE-6 rewrites the `include=` list with the move, and the snapshot test fails
   if a task drops out of the registry.
2. **A task is never renamed.** A merged pair keeps one of the two names.
3. **A deleted task leaves no sender.** Before a task is deleted, nothing dispatches its name:
   no `apply_async`, `delay`, `send_task` or signature, no schedule entry, no route. A message
   for a deleted name that is still queued when a user upgrades is rejected by the worker as
   an unregistered task and dropped. The Celery guide says workers and clients must run the
   same code; an upgrade replaces both, so only a message queued before the upgrade can name
   a deleted task. JOB-3 lists the deleted names for the release notes.

## Work items

### JOB-1 Inventory and classification (R2)

- **Owns:** `inventory/jobs.tsv`, and its own ledger file `inventory/move-map.tasks.tsv` (the 88
  flat modules of `tasks`; columns as in ROOT-1's file). It does not write
  `inventory/move-map.tsv`.
- **Steps:**
  1. Read the Celery docs for the pinned version: tasks (idempotency, `acks_late`,
     `autoretry_for`, `retry_backoff`, time limits), routing, workers, canvas, periodic tasks,
     optimizing.
  2. Build the table from the registered task table (import the app in the backend venv and
     call `celery_app.loader.import_default_modules()`; do not parse decorators): name, module,
     queue, trigger (API, beat, chain, recovery), callers, retry and limit options, idempotent
     or not and why. Reconcile it with the counts above; say why 143 task functions meet 142
     routed or allowlisted names.
  3. Classify each: keep; merge; delete (dead, or a migration every supported upgrade source has
     already run); still needed for upgrades.
  4. A migration task is "still needed" while any release the upgrade rehearsal derives as a
     source predates it. Name that release.
  5. Tasks with no caller or no test, for the usage guard of XL-G. For each task classed
     `delete`, list its senders; an endpoint whose only job is to send it goes on BE-1's
     endpoint list, so BE-7 deletes the endpoint before JOB-3 deletes the task.
  6. Propose the two or three retry policies of JOB-2 from the option values in use, and the
     policy of each task.
  7. A ledger row for every path under `backend/app/tasks`: `keep`, its domain folder, or
     `DELETE` (L5), using BE-1's domain list.
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** every task has a class, a policy and evidence.

### JOB-2 One task policy (R2)

Phase 3a, first in the tasks chain. BE-2 (plan 06) waits for it.

- **Owns:** the five Celery wiring modules; a new module `backend/app/core/task_policy.py`
  for the base task classes (in `core/`, because the top of `tasks/` holds domain folders
  only); decorator lines across `backend/app/tasks/`; `scripts/session-lifetime-allowlist.txt`.
- **Steps:**
  1. Define the three policies JOB-1 proposed (`inventory/jobs.tsv`, column `policy`) as base
     task classes with retry, backoff, acknowledgement and time limits as class attributes, the
     way the Celery guide describes custom task classes. One commit, with unit tests of each
     policy:
     - `none`: early acknowledgement, `max_retries = 0`;
     - `transient`: `autoretry_for` the transient errors, `retry_backoff` from 30 s up to
       `retry_backoff_max` 600 s, `retry_jitter`, `max_retries = 4`;
     - `durable`: `transient` plus `acks_late` and `reject_on_worker_lost`, only for tasks JOB-1
       classed idempotent.
     A row whose `finding` says the retry options configure nothing (no `self.retry`, no
     `autoretry_for`) gets its policy set explicitly.
  2. Move each task to its policy with `base=`, one commit per domain folder; delete the
     options the policy now carries. A task that needs different values keeps them, with the
     reason in one line, and goes on the exception list.
  3. **Late acknowledgement only for idempotent tasks.** The guide: with `acks_late` "the task
     may be executed multiple times should the worker crash". A task JOB-1 classed not
     idempotent keeps early acknowledgement, or is made idempotent first with a test that runs
     it twice. A change of retry, acknowledgement or time limit for a task is a behaviour
     change: say so in the commit, with the old and new values.
  4. Names: nothing to add (every task has `name=`). The task snapshot must stay equal.
  5. Two gaps JOB-1 found, each with a failing test first: the reindex lease covers only the
     dispatch phase of `reindex_transcripts`, not the batches it sends, so a second run can
     start while batches still run; and an overlapping `recover_user_files` skips another
     user's request instead of queueing it.
- **Checks:** unit tests of the policies; the task snapshot test; `test_task_routes_complete.py`;
  `audit-session-lifetime`.
- **Guard:** a test over the registered task table: every task has a named policy or a recorded
  exception; the exception list only shrinks.
- **Done:** per-task settings appear only in the exception list.

### JOB-3 Delete dead tasks; the queue map (R2, R9, R10)

Phase 3a, after JOB-2 **and** after BE-2, BE-4 and BE-5 have merged (all three rewrite imports
in task modules; BE-5 in four of them).

- **Owns:** the task modules JOB-1 classed delete or merge, with their routes, schedule
  entries, `include=` lines and tests; a generated queue-map page in the developer guide, its
  generator and hook stanza; the recovery test; `scripts/guards/check_usage.py` and its test
  (the task-no-test detector, step 6). Not `backend/app/api`: endpoints that sent a
  deleted task were removed by BE-7.
- **Steps:**
  1. Delete in groups by area. Before each group, show that no sender of the name is left
     (`rg` for the name as a string, and for the function as an import). Remove the route, the
     schedule entry and the `include=` line in the same commit; update the task snapshot in
     that commit only, and add a parity-ledger row for each deleted test.
  2. A merged pair keeps one name. `tasks/speaker_tasks.py` (the re-export module) goes once
     nothing imports it.
  3. A migration task stays while any supported upgrade source predates it, with that release
     written beside it.
  4. Generate the queue-map page from `celery_routing.py`: queue, tasks, pool type and
     concurrency constraint, which worker consumes it per footprint, longest task.
  5. Add a test that a job interrupted by a worker restart completes.
  6. Tighten the task-no-test detector of `check_usage.py`: a docstring, a table row or a
     monkeypatched fake that names a task is not a test of it; a test calls the task, runs it,
     or asserts its dispatch. Red first: a planted test file that only names a task in a
     docstring no longer counts. Then baseline the true list, 41 tasks with no exercising
     test (`jobs.tsv`, column `test_files` as XL-3 corrected it), and give each a caller and a
     test, or delete it.
- **Checks:** `test_task_routes_complete.py`; `guard-vulture`; unit collection; generator
  `--check`. The recovery test is pending the full test run.
- **Guard:** a ratchet on the registered task count; hook `queue-map-current` (the coordinator
  adds the stanza at the merge); a test that every queue has exactly one consumer in each
  compose layout; the task-usage baseline.
- **Done:** JOB-1's delete and merge rows are done; the task-usage baseline is empty; the
  deleted names are listed for the release notes; plan 05 reads the worker split from the page.

### JOB-4 SQL placement in tasks (R2, R15)

Phase 3b, beside BE-9a to BE-9c (plan 06), which own the other trees. Two batches of about 100
sites, each done by a fresh agent on the same branch.

- **Owns:** the modules under `backend/app/tasks` listed in the `sql_layer` (73 entries, 200
  sites) and `query_bounds` (2 entries) baselines, their unit tests, the **new** repository
  modules it creates under `backend/app/tasks/<domain>/` (`*_queries.py`), and new plan tests.
  It may call any existing repository function, but writes no repository module outside
  `tasks/`, so it never meets a BE-9 work item in one file.
- **Steps:** the steps of BE-9 (plan 06): move each statement into a repository function that
  takes the session and never commits, behaviour unchanged; before writing one, look for an
  existing function for the same table and predicate and call it; bound the four unbounded
  reads with `yield_per` or a keyset loop; write a plan test for each new public repository
  function. Keep the session-lifetime rule of `backend/app/tasks/CLAUDE.md`:
  `audit-session-lifetime` must pass after each module.
- **Checks:** the unit tests of the touched tasks; `guard-sql-layer`; `guard-query-bounds`;
  `plan-coverage`; `audit-session-lifetime`. Plan tests are pending the full test run.
- **Guard:** the three baselines.
- **Done:** no `tasks/` entry is left in the baselines.

### JOB-5 Typing, docstrings and suppressions in tasks (R15, R16)

Phase 3c, beside BE-8a to BE-8d, with the same steps and commands (plan 06, BE-8 steps 1 to 4)
for the `tasks` tree: about 15 definitions lack an annotation; 88 docstring entries (138
findings); SUP-1a's verdicts. It does not edit `pyproject.toml`: the two strict mypy options go
on the command line, and BE-8a turns them on globally at the end.

- **Owns:** the Python files under `backend/app/tasks`.
- **Checks:** `mypy`; the unit tests of the tree; `audit-session-lifetime`.
- **Guard:** the docstring and suppression-count baselines.
- **Done:** no `tasks/` entry is left in `docstrings.txt` or the suppression counts.

## Depends on

Plan 02. Runs beside plan 06 with two hand-overs in phase 3a: BE-2 starts after JOB-2, and
JOB-3 starts after BE-2, BE-4 and BE-5. An `ignore_imports` line of `backend/pyproject.toml` whose
edge a deleted task removes is deleted in the same commit (plan 06, shared files). The task modules are moved by BE-6 in phase 2. Plan 09 instruments
tasks after JOB-2.
