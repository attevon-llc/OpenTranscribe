# Task modules: per-task detail

Moved from `backend/app/tasks/CLAUDE.md`. Each module sits in a subpackage of `backend/app/tasks/` (find it with `rg --files backend/app/tasks | rg <name>`).

- `search_file_field_tasks.py` — partial index rewrites. `update_file_access_index(file_ids)` rewrites ACL fields for a
  request-bounded list; `update_file_access_index_for_collection(collection_id, collection_deleted=False)` is what the
  collection share and delete routes dispatch (**utility** queue, replayable). It carries only the id and pages the
  members by keyset in the worker (`collection_member_file_id_page`, 200 per pass). A deleted collection has no member
  rows left (`ON DELETE CASCADE`), so it walks the files whose search documents still list the id
  (`search/collection_file_index.py`, a `composite` aggregation resumed with `after`). Never load a collection's member
  ids in a request.
- `rename_propagation_task.py` — `propagate_speaker_rename` / `propagate_title_rename` (+ `rename_digest_task.py`: `regenerate_rename_digests`)
  (**cpu** queue, issue #405). Chunk docs snapshot the speaker display name and the file title
  at index time; renames used to touch only the speaker and full-document indices, so chat's
  speaker scope (an exact `terms` match on the CURRENT name) silently lost every pre-rename
  chunk. Dispatch through `dispatch_speaker_rename` — it coalesces `(file_uuid, old_name)` pairs
  per file — and **capture the old name before the overwrite**: after the commit, Postgres
  cannot say what the chunks were indexed with. Three rules the follow-up round added:
  - **Key on the CANONICAL indexed label,
    `app/services/privacy/redact_view.py::canonical_speaker_label_for_row`** — the SAME resolver the
    chunk-index writers (`search_indexing_task`, `reindex_task`) call. Keying on `display_name`
    alone missed a *cleared* label (a legal `{"display_name": ""}`, which reverts to the
    diarizer label) and an edit to `name` alone; keying on the older `display_name or name`
    chain (removed in issue #605) additionally missed a confident VOICEPRINT
    `suggested_name` (`suggestion_source` `voice_match`/`profile_match`; an LLM one is never
    the label, see `app/utils/CLAUDE.md`) — the indexer trusts one at `confidence >= 0.75` and eight
    repair/propagation call sites kept computing the pre-suggestion value, so a rename
    computed the wrong `old_names`, the `update_by_query` matched nothing, and it logged
    `status: success` while the drift survived. `SpeakerRenameTracker.record`/`.flush` is the
    seam every writer of `suggested_name`/`confidence` must route through too, not just a
    `display_name` write — five writers previously dispatched nothing at all when a
    suggestion alone moved the canonical label.
  - **Both tasks re-resolve their target from Postgres at run time**, so two renames dispatched
    close together converge instead of inverting. `A→B` and `B→C` are unordered on an 8-way
    queue; if `B→C` ran first it matched nothing and `A→B` then wrote **B**, recreating #405's
    own bug. Pass `speaker_id` so the task can re-read.
  - **`version_conflicts` is read and retried.** `conflicts="proceed"` only means "do not abort
    the whole update_by_query"; nothing re-examines the skipped documents, so a concurrent
    title+speaker rename left a subset of chunks stale while reporting success.
  - Scope differs on purpose: **title covers the whole file plane** (a digest inherits `title`
    and renders it as a citation), **speaker covers the chunk plane only** (a digest has no
    `speaker` field and its prose bakes the name — regeneration, not rewriting, is the fix).
  - ⚠️ **A PROFILE rename reaches the chunk plane only through its member speakers**
    (issue #675). `SpeakerProfile.name` is indexed nowhere — the chunk writers resolve
    `canonical_speaker_label_for_row(speaker)` and never look at a profile — so re-applying
    the name to every member and dispatching are **one unit**:
    `services/speaker_profile_rename.apply_profile_name_to_speakers` is that unit's single
    implementation, shared by the **two** endpoints that rename a profile
    (`PUT /speakers/{uuid}` with `profile_action="update_profile"`, and
    `PUT /speaker-profiles/profiles/{uuid}` — the Speakers page's editor, which did neither
    half until #675). Dispatch without the rewrite writes a name Postgres does not hold and
    the next reindex reverts it; the rewrite without the dispatch is the #675 bug itself, and
    there is no repair path — `search_index_maintenance` only finds files with **no** chunks,
    so it cannot fix chunks holding a merely-wrong value. Dispatch carries **no**
    `speaker_id`: a profile-wide rename sweeps many speakers and has no single id to re-read.
    Covered by `tests/api/test_rename_propagation_dispatch.py::TestSpeakerProfileUpdateEndpoint`.
- `search_indexing_task.py` + `search_index_sweep_task.py` — a completed transcript must never
  silently miss the search index (#1182). The indexing task retries over
  `SEARCH_INDEX_RETRY_HORIZON_S` (exponential, capped, jittered; `services/search/index_retry.py`)
  at `EmbeddingPriority.PIPELINE_RETRY`, and keeps its `search_indexing` row `pending` while retries remain, then parks as
  `waiting` (`services/engine_roles/CLAUDE.md`). The beat sweep re-dispatches files whose latest row is `failed`
  or missing. Indexing writes go through `opensearch_service.client.call_idempotent_write` (own
  timeout + timeout retry; only for writes with an explicit `_id`) — never raise the client-wide
  timeout, which would also slow searches.
- `ingest_artifacts_task.py` — `artifacts.generate_file_facts` (**nlp** queue, #383 Phase 2).
  Builds the deterministic ingest artifacts (statistics, extractive digest with per-sentence
  provenance, keyphrases) and upserts `file_facts`. It rides the nlp pool because that is the
  CPU-only enrichment pool, **not** because it calls a provider: unlike every other task on
  that queue it must NOT return early when no LLM is configured — the no-LLM deployment is
  exactly who it exists for (#403 D6). Dispatched fire-and-forget from
  `transcription/enrich.enrich_and_dispatch`; logic lives in
  `services/ingest_artifacts/` (its own CLAUDE.md).
- `transcription/enrich.enrich_and_dispatch(media=False)` — the fan-out for a file with a transcript
  and no audio (an imported transcript, #797): indexing, file facts, redaction detection, summary and
  topics still run; speaker attributes and speaker clustering are never dispatched (they read the
  waveform and voiceprints) and so never appear in the plan. Default `media=True` is unchanged.
- **Cancellation, recovery and retries**: `transcription/cancellation.py` (what a user cancel does when the cooperative flag is missed), `recovery.py` / `recovery_tasks.py` (startup and periodic recovery), superseded task rows (#1185), ONE retry policy in `services/transcription/transcription_retry.py`, retries keep their place, and a cold shutdown hands the stage back rather than acking it. Detail: `backend/app/tasks/transcription/CLAUDE.md`.
- `erasure_reconciliation.py` — `gdpr.erasure_reconcile`, **utility** queue, daily 04:40; and
  `gdpr.erasure_execute_due` (hourly :35, issue #1105), phase 0 alone: scheduled erasures run within
  an hour of `scheduled_for`, the daily sweep stays the guarantee.
  Finishes GDPR Art. 17 erasures that a legal hold deferred, and re-erases subjects a
  backup restore brought back. `takedown_service.release_file` calls its
  `notify_hold_released` for latency; **the schedule is the guarantee** — a hold can also
  be cleared by a DB edit or a restore, and a hook alone has a silent failure mode.
  Phases: 0 scheduled erasures that came due, any scope (`scheduled_erasure_service.execute_due_requests`), 1-2
  open entries, 3 completed entries (user/organization row back; `org_member` re-run bounded by time),
  4 index-level check (`erasure_index_reconcile.run_index_phase`). Result keys: `self_erasure_due`,
  `self_erasure_executed`, `org_member_rerun`, `org_member_needs_review` (replaced
  `org_member_manual_review`), `index_resurrections_redeleted`, `index_resurrected_entries`,
  `index_unverified`. Design rationale (what the ledger must never store, why the org-member re-run is
  time-bounded) lives in `app/services/CLAUDE.md`.
- `legal_retention.py` — `legal.acceptance_retention_sweep`, **utility** queue, daily 05:10: deletes pseudonymised `legal_acceptance` rows past `retain_until` (v451) under `SET LOCAL opentranscribe.legal_retention_sweep = 'on'`, the only DELETE the guard trigger admits. Bounded at 500 per tick.
- `audit_retention.py` — `audit.retention_sweep`, **utility** queue, daily 05:15, no-op while `AUDIT_LOG_RETENTION_DAYS` is 0 (default; positive values must be >= 365, enforced at startup AND inside the `audit_prune` SQL function). Calls `audit_prune` for `auth_config_audit` and `support_access_use` only (SECURITY DEFINER; the only way the app role deletes audit rows). Ledger, takedown and grant rows are never pruned. Also deletes the OpenSearch indices `audit-logs-YYYY.MM` whose month ended more than the value ago (`services/audit/audit_index_retention.py`: exact names only, floor enforced again, a cluster failure never stops the Postgres half).
- `audit_outbox_relay.py` — `audit.outbox_relay`, **utility** queue, every 60 s (v459, issue #1329). Delivers pending `audit_outbox` rows (governance audit events staged in the change's own transaction, and every outcome event `audit_logger.log` spooled via `services/audit_spool`; each API process also drains on a wake-up thread, this is the backstop) through `services/audit_outbox.relay`, one bulk request per claim (`AuditLogger.deliver_many`): claim with `FOR UPDATE SKIP LOCKED` as a short committed lease, deliver outside any transaction, record outcomes; a down sink fails the whole claim once, each row backing off 30 s doubling to 5 min. Deletes `sent` rows after 7 days and logs the stuck count (pending > 15 min, or `rejected`) at ERROR; the API gauge is `audit_outbox_stuck_events`.
- `voiceprint_retention.py` — `privacy.voiceprint_retention_sweep`, **utility** queue, daily 05:25, off unless `privacy.voiceprint_retention_months` > 0. Selects due files (every linked profile stale by `last_interaction_at`, file older than the cutoff, not held, voiceprints present; at most 200) and dispatches `PurgeScope(kind="files")`; returns `unavailable` while this build's purge has no files scope. Stale profiles left empty are listed, never deleted.
- `privacy_retention.py` — `privacy.retention_sweep`, **utility** queue, daily 05:35, `soft_time_limit` 900 / `time_limit` 960 (#1132). Four independent steps in `services/privacy/retention_steps.py`, each at most 200 rows per run, each off while its setting says keep: stale-profile expiry (`erase_voiceprints` = a `profile` purge with `purge_reason=retention`, or `delete_profile`; held-file profiles skipped), consent records past `retain_until`, export archives (object deleted verified, then `expired`; jobs stuck over 6 h `failed`), closed requests past `retain_until`. A step that fails is reported `error` and the rest still run.
- `privacy_purge_task.py` (beat half) — `privacy.purge_reverify`, **utility** queue, quarter-hourly at :11/:26/:41/:56 (v461, #1334). Takes `privacy_purge_pending` rows older than `purge_pending.REVERIFY_GRACE_SECONDS` (1 h): deletes and measures their cluster-centroid documents, drops a row once nothing is left, audits each row under the purge's own task id and scope (`phase: reverify`), and fails a purge whose task row is still pending/in progress with `reason: interrupted`. One indexed query when nothing is outstanding. Runs under the fail-closed `privacy_purge_reverify` task lock so the beat tick and the admin's `purge-reverify` never take the same rows (an overlapping run returns `skipped: 1`).
- `search_availability_task.py` — `search.availability_reconcile`, **utility** queue, quarter-hourly at :08/:23/:38/:53, plus a scoped dispatch (`file_ids`) from a trash/restore whose synchronous index stamp failed (#1101). Rewrites the `availability` field of every per-file OpenSearch document from the row (`services/search/availability_stamp.reconcile`): the whole trash stamped `trashed`, files the index still reads as trashed but whose row is live stamped `available`. Scoped runs retry with backoff (30 s doubling to 15 min, 6 tries); beat runs raise and wait for the next tick. Replayable: every run recomputes from Postgres. Idempotent update_by_query calls that match nothing when the index agrees.
- `auth_mail_tasks.py` — `auth_mail.password_reset` / `.email_verification` / `.invitation` / `.security_notice`, **utility** queue. Credential-bearing mail leaves the HTTP request here so the request does identical work whether or not the account exists (look it up, dispatch). Arguments are ids only; the single-use token is minted inside the task (`auth/password_reset.deliver_password_reset`, `auth/email_verification.deliver_verification`, `auth/invitations.deliver_invitation`), never passed or logged. `EmailTransientError` retries (`autoretry_for`, `retry_backoff`, `max_retries=4`); a final failure is audited or logged by the delivery body, not raised. Round-trip tests use the `run_auth_mail_inline` fixture, dispatch assertions `auth_mail_dispatches`.
- `telemetry.py` — `telemetry.usage_report`, **utility** queue, hourly at :47 (#1019). The opt-in anonymous usage report: `services/telemetry.send_if_due` sends nothing unless a super admin turned it on AND `off_reasons()` is empty. It is a DOUBLE opt-in: the images ship `DO_NOT_TRACK=1` (kept on purpose, it also quiets any library honouring it), so an operator first sets `DO_NOT_TRACK=0`; only 0/false/no/off/empty read as unset (`DO_NOT_TRACK`, `OPENTRANSCRIBE_TELEMETRY` not a yes, `OPENTRANSCRIBE_DEMO_MODE`, no `OPENTRANSCRIBE_TELEMETRY_PROJECT_KEY`), then one 5 s POST a day (+/- a per-install hour), never retried; the due check reads the last ATTEMPT so an unreachable receiver is tried daily, not hourly. Exactly four fields (`PAYLOAD_FIELDS`); adding one means bumping `TELEMETRY_SCHEMA_VERSION` and `docs-site/docs/operations/telemetry.md` together (`test_telemetry_report.py` compares them). Not replayable.
- `directory_sync_task.py` — LDAP reconciliation/deprovisioning, **cpu** queue.
  `directory.sync_check_schedule` runs from beat every 15 min, reads the DB-stored cron
  (`directory_sync.schedule`), and dispatches `directory.sync_run` when due — so changing the
  schedule needs **no beat restart**. It claims the window by stamping
  `directory_sync.last_run_at` *before* dispatch, and the run itself takes a Redis lock, so a
  double tick cannot start two passes. Policy and safety rules live in
  `services/auth/directory_sync_service.py`; this module is only the scheduling shell.
- `account_lifecycle.py` — FedRAMP AC-2 account-inactivity expiration, **utility** queue.
  `account.inactivity_sweep` runs from beat daily (04:25), locked, no due-check split (unlike
  `directory_sync_task`'s admin-configurable interval, this sweep's cadence is fixed and it
  either runs or is a no-op via `ACCOUNT_EXPIRATION_ENABLED`). Policy and safety rules live in
  `services/accounts/account_lifecycle_service.py`; this module is only the scheduling shell.
- `org_content_transfer_task.py` — `org_content_transfer.restamp` (#1104), **utility** queue. Re-points a transferred member's search documents at the new owner, selecting by the moved file/profile/cluster ids (never by old `user_id`, so a held file the member keeps is untouched). `autoretry_for` OpenSearch errors and `RestampIncompleteError`, `retry_backoff`, `max_retries=8`, `acks_late`, `reject_on_worker_lost`; idempotent because documents already on the new owner are not selected. The tables that move live only in `services/org_content_transfer._TABLES`; core's caller is `user_deletion_service.hand_over_org_content`, the managed edition calls the service directly. Real-OpenSearch proof: `tests/integration/test_org_content_transfer_opensearch.py`.
- `privacy_export_task.py` — `privacy.export_build` (#1132, #796), **utility** queue. Builds the JSON archive of a person's data (`services/privacy/export/runner.py`): paged reads in short sessions, upload with no session open, `acks_late` + `reject_on_worker_lost` (idempotent: a rerun overwrites the same key), `autoretry_for` storage outages with backoff, `soft_time_limit=1800`. Failure codes on the row are fixed words (`too_large`, `subject_gone`, `storage_unavailable`, `timeout`, `failed`).
