# 07 Background jobs (Celery)

## Goal
A small, documented set of queues and tasks. Every task is idempotent and retries the same way,
and one state machine tracks a job from upload to done. That set is the base that plan 05 merges
workers on.

## Evidence
- 88 task modules and about 151 task definitions in `backend/app/tasks/`.
- The media pipeline moved to the Rust engine. The Python job layer grew around the old pipeline, and some
  orchestration, recovery and migration tasks may now be dead, duplicated or one-off (for example
  finished data migrations such as `embedding_migration_v4_*`).
- Retry, timeout and acks behaviour is set per task rather than by one policy.

## Approach
1. **Read the Celery docs first** (stable):
   - tasks: idempotency, `acks_late`, `autoretry_for`, `retry_backoff`, time limits;
   - routing;
   - workers;
   - canvas;
   - periodic tasks;
   - optimizing (prefetch).
2. **Inventory.** List each task with its queue, trigger (API, beat, chain, recovery), callers, retry and timeout settings,
   whether it is idempotent, and its last real use. A script can build most of this from the decorators and call sites.
3. **Classify each task:**
   - keep;
   - merge (duplicates);
   - delete (dead, or a finished one-off migration);
   - move to the engine (media work still in Python).
4. **One task base class or decorator policy** for retries, time limits, acks and logging. One job-state module owns the
   status transitions (pending, running, done, failed, cancelled) and every task writes through it.
5. **The queue map:** the documented list of queues and which worker consumes each. Plan 05 merges workers from it.
6. **Guard:** a test that every task is in the queue map and uses the shared policy, and a ratchet on the task count.

## Lanes
- JOB-1: inventory and classification (read-only).
- JOB-2: shared policy and job-state module.
- JOB-3..n: merges and deletions by area.
- JOB-4: queue map and guard.

## Done when
- Every task is in the queue map with one policy.
- Dead and one-off tasks are removed.
- Recovery after a worker restart is proven by a test.

## Depends on
02. Runs beside 06.
