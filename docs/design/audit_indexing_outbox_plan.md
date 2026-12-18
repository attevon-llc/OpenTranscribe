# Audit indexing off the request thread (outbox for every audit event)

**Status:** implemented on `lane/audit-outbox-1127` (v0.7.0). Where this text and the code differ, the code wins; differences found while building are listed in section 8. **Finding:** load test "audit M8".

## 1. Problem

`AuditLogger.log()` indexes into OpenSearch on the request thread (2 s write timeout, once per
event), so a slow OpenSearch makes user requests slow. Login's two events were already moved
(`api/endpoints/auth/login_completion.py` hands them to `services/audit_outbox.py`) and
governance events are staged in the change's transaction (`v459`, #1329), but about 100 other emit sites still call `audit_logger.log()` and still index synchronously:
failed logins, lockouts, MFA, logout, token refresh, admin actions, exports, purges, denials.

Constraint (owner): moving the work must not weaken durability. An event is never lost because
OpenSearch was slow or down, and a request that must be audited does not succeed with no durable
record.

## 2. Documented pattern, and what is already built

* **Transactional outbox** (microservices.io, "Pattern: Transactional outbox"): write the message
  to an outbox table in the local transaction, relay it afterwards. Page issues: the relay may
  publish twice after a crash, so the consumer must be idempotent; ordering follows the outbox
  order. Both are already handled by `services/audit_outbox.py`: sink document id = `event_uuid`
  with `op_type=create` (a resend is a 409 and indexes nothing); claim in id order.
* **Relay claim**: `SELECT ... FOR UPDATE SKIP LOCKED` (PostgreSQL `SELECT` docs, "The Locking
  Clause"), committed at once as a lease, so no transaction spans the sink round trip.
* **Celery 5.6.3 tasks guide**: tasks should be idempotent; `acks_late` re-runs a task whose
  worker crashed; `retry_backoff` is exponential with jitter. The relay body is idempotent, so a
  re-run is safe; backoff is per ROW in the table (`next_attempt_at`), not per task, so the beat
  task needs no `autoretry_for`: the next beat tick is the retry.
* **opensearch-py 3.2.0 `helpers.streaming_bulk`** (read from the installed source,
  `opensearchpy/helpers/actions.py`): per-action `_op_type`/`_index`/`_id`, yields `(ok, item)` in
  action order, `raise_on_error=False` returns item failures instead of raising, a transport
  failure of a chunk raises with `raise_on_exception=True`. One round trip per batch instead of one
  per row.
* **SQLAlchemy 2.0.55 pooling** ("Connection Pooling": `pool_size`, `max_overflow`,
  `pool_timeout`; a checkout waits `pool_timeout` when the pool is exhausted): a second checkout
  from the SAME pool by a thread that already holds one can deadlock a saturated pool (the load
  test had it 60/60). The spool therefore uses its own small engine.

So the outbox, the relay, the beat task, the metrics gauge and the retention prune exist. What is
missing: a way for `log()` to use them, and bulk delivery.

## 3. Design

### 3.1 Classification of audit events (the part that must stay correct)

| Class | Emit path | Guarantee | Why |
|---|---|---|---|
| A. Atomic with a change | `stage()` / `stage_content_event` / login `create_refresh_token(audit_stager=)`, BEFORE the commit | Row commits or rolls back WITH the change; failing to stage fails the request | A governance change (membership, visibility, hold, held-file edit, a sign-in) with no record must not exist. Unchanged by this work. |
| B. Outcome events | `audit_logger.log(...)` (every other emit site) | Row committed in PostgreSQL (own short transaction) BEFORE `log()` returns; the audit line is written at once; the sink write happens later | The event often describes something that did NOT commit (a refusal, a failed login) or has no transaction, so it must survive the caller's rollback: a separate commit is correct. Durable in PostgreSQL, so OpenSearch being slow or down cannot lose it. |
| B-degraded | `log()` when the spool insert itself fails (PostgreSQL down or the spool pool exhausted) | Exactly today's behaviour: synchronous index attempt, then the fallback file, ERROR logged | Never worse than before; PostgreSQL being down fails the request anyway. |

No class-B emit site needs the event searchable before its response is sent (checked: the only
readers of the audit index are the two admin audit routes and their exports, the erasure receipt
count, and the retention sweep; none runs in the request that wrote). Gates that read the index
right after an action already poll (`feature-checks.sh` audit-search, release-tests); integration
tests that read the index directly call `audit_outbox.relay()` first (see section 6).

### 3.2 Write path

New `app/auth/audit_spool.py` (not in `services/`: `app.auth` may not import `app.services`):

* `spool(event) -> bool`: one INSERT into `audit_outbox` (the v459 table, no schema change) on a
  dedicated lazily built engine, per process id (fork-safe): `pool_size=2`, `max_overflow=3`,
  `pool_timeout=2 s`, statement timeout 2 s, same `connect_args` as `app.db.base`. Returns False
  on any `SQLAlchemyError`/`OSError` (logged at WARNING once per failure, never raises).
* The payload is the event document unchanged plus the reserved key `_line_written`, stripped
  before indexing, so the document on the wire (OpenSearch and the audit line) is byte-identical.
  Reason for the key rather than a column: no migration, detection arm or downgrade loss for a
  one-bit internal flag; the key never reaches the sink. (Open question 1.)
* `AuditLogger.log()`: build event; write the audit line (real time, as today); if
  `AUDIT_LOG_TO_OPENSEARCH`: `spool()`, on success `wake_drainer()`; on failure the B-degraded path.
  When OpenSearch indexing is off, nothing is spooled (there is no sink).

### 3.3 Drain

* **Relay switches to bulk.** `AuditLogger.deliver_many(items)` replaces `deliver`: groups by
  monthly index (`_ensure_index` once each), `streaming_bulk(..., _op_type=create, _id=event_uuid,
  raise_on_error=False, chunk_size=AUDIT_OUTBOX_BATCH_SIZE)`, per-item outcome: 201 sent, 409
  already in sink (idempotent), 400 `rejected` (poison row: stops retrying, ERROR, counted by the
  stuck gauge), 429/5xx retry that row with backoff. A transport failure of the whole call raises
  `AuditSinkUnavailableError`: every row of the batch gets `attempts + 1` and the batch backoff
  (a down sink is asked once per pass, not once per row). The audit line is written per sent row
  without `_line_written` (governance events), so a line is emitted exactly once per event.
* **Trigger.** `wake_drainer()` sets a `threading.Event`; one daemon thread per process (started
  lazily, restarted after a fork by pid check) loops: wait for the event (5 s timeout), clear it,
  run `audit_outbox.relay()` passes until a pass claims less than a batch or retries. Wakeups
  coalesce, nothing queues, the request thread only does `Event.set()`. Reason it is not a Celery
  `.delay()` from the request: a broker publish is itself a network call that can block the request
  when Redis is slow, the same failure mode being removed. Celery stays the durable backstop: the
  `audit.outbox_relay` beat task (every 60 s, utility queue, existing) drains anything the thread
  missed (process killed, sink was down) and prunes/reports. Both claim with `SKIP LOCKED`, so they
  never deliver the same row twice, and delivery is idempotent anyway.
* **Ordering.** Claim `ORDER BY id`; bulk preserves action order; within one index the document
  `timestamp` is the event's own, so search order never depends on delivery order. Strict
  delivery order is not promised across a retry (a failed row is delivered after later ones), by
  design: the document carries the timestamp.
* **Poison rows / metrics.** Unchanged: `rejected` status, `audit_outbox_stuck_events` gauge,
  ERROR log from the beat task. New counters on `/metrics`: `audit_spool_total{result=spooled|degraded}`
  (spooled in PostgreSQL vs fell back to synchronous), so an operator sees the fallback happening.

### 3.4 Read paths and wire format

`audit_query`, `audit_export`, the erasure receipt and the retention sweep read OpenSearch and are
untouched. The event document and the audit line are unchanged. Events become visible in the index
after the drainer's next pass (normally well under a second) instead of before the response.

## 4. Standards checklist (global rules)

* Database: no query per row (bulk claim, bulk record), SQL stays in the relay/spool modules,
  bounded dedicated pool, an index already serves the claim (`ix_audit_outbox_due`, v459).
* API: handlers never block on the sink; timeouts and bounds on every call (2 s pool/statement
  timeout on the spool, 10 s bulk timeout on the drain client).
* No dead code: `AuditLogger.deliver` is replaced by `deliver_many`; the synchronous index path
  remains only as the documented B-degraded fallback.
* Checks: unit tests below, `safe-precommit.sh run --files`, `audit-tests.py`.

## 5. Commits

1. `docs(audit): plan for indexing every audit event off the request thread` (this file).
2. `feat(audit): deliver outbox rows to the sink in one bulk request` (`deliver_many`, relay).
3. `feat(audit): write outcome events to the outbox instead of indexing on the request` (spool,
   `log()`, drainer, metric).
4. `docs(audit): describe the audit outbox for every event` (docs-site, CLAUDE.md files, CHANGELOG).

## 6. Tests

Lane (no database): `tests/unit/auth/test_audit_bulk_delivery.py` (fake client: per-item
201/409/400/429, transport failure, month grouping, line written once, `_line_written` stripped),
`tests/unit/auth/test_audit_spool_log.py` (log() spools and indexes nothing, falls back when the
spool fails, wire document unchanged, nothing spooled when indexing is off), drainer coalescing and
fork restart. Each shown red on the old code.

Pending wave run (need PostgreSQL / OpenSearch): the updated `tests/unit/audit/test_audit_outbox.py`
(bulk fake), `tests/integration/test_audit_spool_live.py` (real spool insert, relay, document in
a throwaway index, OpenSearch down then up loses nothing, slow OpenSearch does not slow `log()`),
the FIPS/security suites and lifecycle gates (they read the index; those that read immediately
call `audit_outbox.relay()` or poll).

## 7. Open questions

1. Resolved in review: a `line_written` column (v472), see section 8.
2. Beat interval stays 60 s. With every event now in the table and bulk delivery (a down sink is asked once per pass), the lease is 120 s (above the worst pass: a few 10 s index checks and a 10 s bulk) and the retry cap 5 min, below Celery's own `retry_backoff_max` default of 10 minutes (Celery 5.6 tasks guide); the old 300 s lease and 1 h cap were sized for one request per row.

## 8. As built (differences from sections 3 and 5)

* The spool, its engine and the drainer are one module, `app/services/audit/audit_spool.py`, not
  `app/auth/audit_spool.py`: the layer contract forbids `app.auth` importing `app.services`, and
  the drainer calls the relay. `AuditLogger` holds an `async_recorder` hook that
  `audit_spool.install()` sets (API lifespan only: workers do not install it, because a spool pool in every prefork child overruns the connection budget, so a worker indexes synchronously with the fallback file; the pool is 1 + 1 per API process and counted in `test_db_connection_budget.py`);
  a process that never installs it indexes synchronously.
* The `_line_written` payload key became the column `audit_outbox.line_written BOOLEAN NOT NULL DEFAULT false` (migration v472, detection arm, consistency test): delivery state belongs in a typed column, and `payload` stays exactly the document the sink receives. `deliver_many(items, line_written=ids)` takes the ids whose line `log()` already wrote.
* Setting `AUDIT_LOG_ASYNC_INDEXING` (default true) switches the spool; the unit suite forces it
  false because the spool opens the stack's real database.
* Commits: plan, bulk delivery, spool, then docs/CHANGELOG/live test.
* Bounded fallback (review S5): the spool engine sets libpq `connect_timeout` 2 s (a pool timeout
  does not bound a new connect), pool wait 0.5 s, statement timeout 1 s. After a failed write the
  spool is skipped for 5 s, so a down PostgreSQL costs one connect attempt per window and every
  other event goes straight to the 2 s synchronous index write. Worst case for one event is
  about 2 s + 2 s, once per window; "never worse than before" holds from the second event on.
* The drainer waits with no timeout (the plan said 5 s); shutdown joins it for up to 5 s so a pass
  in flight finishes instead of leaving rows leased. A forked child disposes the inherited
  engine with `close=False` and builds its own.
* The slow-OpenSearch live case of section 6 was dropped: the request never talks to OpenSearch
  now, so the unit test that `log()` indexes nothing when the spool takes the event is the proof.
* Class B ordering, recorded from review: an outcome row commits on its own connection, so a
  `SUCCESS` event an emit site logs before its own `db.commit()` stays recorded if that commit
  fails. Right for refusals and failed sign-ins; follow-up: find `log(..., SUCCESS)` calls made
  before the commit and move them after it or to `stage()`.
* Processes that never call `install()` (CLI scripts, migrations, beat, Celery workers) index
  synchronously with the fallback file behind them, as before 0.7.0.
