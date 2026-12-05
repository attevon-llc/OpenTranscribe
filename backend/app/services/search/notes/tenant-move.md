# Tenant moves between embedding spaces (#978 SM-C)

Plan: `docs/design/v080_search_phase2_plan.md` section 10.5. Code: `tenant_move.py` (begin, flip,
abort), `tenant_move_end.py` (rollback, retention), `space_admin.py` (validate, start, cancel,
roll back, show), `tasks/tenant_move_task.py` (Celery), `tenant_move_db.py` / `tenant_move_queries.py`
(the only SQL), `tenant_move_progress.py` (heartbeat and stop flag).

## One run engine

A move is a `search_index_run` of kind `tenant_move`, driven by the rebuild's own parts:
`chunk_rebuild_run` (record, dirty lease), `chunk_rebuild.catch_up` / `verify_and_repair` (with a
tenant `filters=`), the same copy batches and `TranscriptIndexingService(target_index=...)`. Never
add a second engine beside it. Differences, each with a reason:

- **No freeze.** The source index is shared with other tenants. The move catches up in a loop,
  verifies THE TENANT'S documents, flips the `search_tenant_space` row (a compare-and-set on
  `generation`), then waits `POST_FLIP_GRACE_SECONDS` and sweeps once more for writes that were in
  flight at the flip. The dirty lease is held until that second pass ends.
- **The flip is a row, not an alias swap.** Aliases only change when a new space's family is created
  (`transcript_chunks__<space>_0001`, behind its read, write and `transcript_chunks_all` aliases).
  A target whose identity is the original family's copies INTO the original family
  (`space_routing.target_family`); that family is never deleted.
- **After the flip the retained source copy goes stale on purpose**, so the second pass does not
  verify against it. Verification runs once, before the flip.
- **Shared indices:** every compare, sweep and delete carries `tenant_scope.org_filter_clauses`, and
  `copy_tenant_files` never copies or deletes a file that belongs to another tenant.
- **The personal scope** pins every organization that follows it (`pin_unassigned_organizations`)
  first, in the same transaction as its flip, so no organization's reads move without its documents.

## The slot (v477)

`uq_search_index_run_one_active` is held by building, swapping and rolling-back runs of any kind and
by a `rebuild`/`copy` through its whole window. A `tenant_move` in its window (`swapped`) does NOT
hold it: its window is per tenant (`uq_search_index_run_open_move_org` / `_personal`). So a move and a
rebuild exclude each other while either runs, but one tenant's week of retention never blocks the
others. `models.search_index_run.ACTIVE_STATES_SQL` is the one statement of that rule (the test twin is `tests/unit/_rebuild_run_store.holds_slot`).

## Where it stands is read from Postgres

`finalize` and `finalize_rollback` are re-entrant: "flipped" is `search_tenant_space.space_id` /
`pending_space_id`, never remembered. The hourly `search.tenant_move_maintain` re-drives a move that
holds the slot and whose heartbeat (`tenant_move:alive:<run>`, 15 min) expired, and ends the window
of moves past `SEARCH_INDEX_ROLLBACK_RETENTION_HOURS`. A cancel sets the stop flag BEFORE it removes
the copy, and leaves the slot last.

## Reads during a move

Unchanged until the flip: `space_routing.resolve` ignores `pending_space_id`. A source space whose
served model failed its check answers BM25 only (`SpaceHandle.semantic_available`); no query is
ever embedded by the pending target's model.

## Erasure

Deletes and rewrites go through `transcript_chunks_all`, which every family's indices join at
creation, so a tenant mid-move and the retained copy are reached. The erasure receipt counts over
the family pattern instead (`stores_external._os_chunks`), independently of that alias.
