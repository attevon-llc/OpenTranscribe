# app/db — session factory + the startup migration runner

## Purpose

**Alembic is the sole schema authority.** `migrations.py:run_migrations()` runs in the
one-shot migrate step (`python -m app.startup.migrate`, the compose `migrate` service) and,
where `RUN_MIGRATIONS_ON_STARTUP=true` (the default, and the dev stack), in the backend
lifespan (`app/main.py`). It handles three cases: empty DB → `upgrade head`;
existing *untracked* DB → detect version, `stamp`, then upgrade; already tracked → apply
pending. `alembic upgrade head` by hand is **production-only**, and skips the post-upgrade
work below — prefer `python -m app.startup.migrate`. Design and citations:
`docs/design/migrate_job_plan.md`.
There is no SQL bootstrap file: the legacy `database/init_db.sql` was removed in v0.7.0
(pre-Alembic v0.3.3 databases built from it are still detected and stamped).

## Key files

- `migrations.py` — the runner plus `_detect_schema_version()` (`schema_detect.ladder.detect_version`:
  every probe, then the first matching arm of the newest-first ladder, or `v010_baseline`).
- `schema_detect/` — one module per era, each with its probes (`probe(cat, tables)` → a frozen
  facts dataclass) and its slice of arms (`ARMS`, newest first): `legacy.py` v010-v366, `cloud_seams.py` v367-v376, `auth_identity.py` v377-v388,
  `ingest_tenancy.py` v389-v433, `governance.py` v434-v462, `data_safety.py` v463-v484, v486, v490-v492, v493, v494, v495 and v496 (v496 is data-only: it replaces stored local-model choices the engine does not serve and always writes its `system_settings` record `asr.unserved_model_replacement`, so its arm keys on that row via `has_setting`; v495 adds `user_llm_settings.is_enabled` (the connection's on/off switch, NOT NULL DEFAULT true), keyed on that column; v494 adds `media_file.source_kind` for imported transcripts, keyed on `ck_media_file_source_kind`, created last; its partial index `ix_media_file_user_source_kind` is built after the upgrade, `app/db/source_kind_indexes.py`; v490 `llm_task_assignment`, v491 connection health + `provider_options`, v492 `usage_event.llm_config_id` whose index is built after the upgrade, `app/db/llm_usage_indexes.py`; v493 adds the note-template columns on `summary_prompt`, keyed on `ck_summary_prompt_text_sha256`, created last; v483 drops the speaker-count columns and saved keys, so its arm keys on their ABSENCE, reading `DETECT_SQL` through `governance.revision_module`; v486 drops the CPU-Whisper cold-start column and the stored Hugging Face token, so its arm keys on their ABSENCE too; its arms
  build on `governance.matches_v462`), `privacy_rights.py` v498-v503 and v523 (v523 `ix_erasure_ledger_completed` + `ix_erasure_ledger_index_check`, partial indexes for the sweep's finished-row reads, keyed on both names; v502 is data-only: it lower-cases every stored account email no other account holds in another case, leaves such pairs as they are and always writes its `system_settings` record `auth.email_case_normalisation` (counts and the twins' account ids, never an address), so its arm keys on that row via `has_setting`; v501 drops the redundant `idx_media_file_uuid` and `ix_media_file_is_quarantined`, keyed on the ABSENCE of both; v500 is `CREATE EXTENSION pg_trgm`, keyed on the `show_trgm` function; #1132: v498 `voiceprint_consent_record` + its guard `trg_voiceprint_consent_record_guard` and `speaker_profile.consent_state`/`consent_record_id`/`restricted_at`, keyed on `ck_speaker_profile_consent_state`, created last; v499 `privacy_export` + `data_subject_request`, keyed on `ck_dsr_extension`, created last; both downgrades refuse while rows exist; arms build on `data_safety.matches_v497`). `ladder.py` runs every probe oldest era first and
  concatenates the slices newest era first (`LADDER`), pinned by `test_schema_detection_ladder.py`.
  Probes never write SQL: they ask `catalog.py`'s `Catalog` (`has_column`, `has_index`, ...;
  `PgCatalog` = `sqlalchemy.inspect` for columns, one bound `pg_catalog` query per name;
  only a data-only revision's `DETECT_SQL` uses `has_row`); the test fake implements it too.
- `base.py` — `engine`, `SessionLocal`, `Base`, `get_db()`, `build_libpq_options()`.
  `session_utils.py` — `session_scope()` (tasks), `session_or_own(db)` (a route passes its session, a worker
  none), `get_refreshed_object`. One session per request: `tests/unit/db/test_request_paths_use_one_session.py`.
- `keyset.py` — the one keyset (seek) paging helper, never `OFFSET` (`list_indexes.py`: the `(scope, sort, id)` indexes of the user-facing keyset lists, the two `legal_acceptance` recency indexes, the admin name order and the partial takedown review indexes; `lookup_indexes.py`: the `lower(email)` index (UNIQUE `uq_user_lower_email` when no two accounts differ only in case, else the plain `ix_user_lower_email`, `ensure_email_index`, audit D9) and the super-admin partial index on `user`; all built by `_retry_concurrent_indexes`, no revision, each proved by a natural plan test; `trigram_indexes.py`: the four `gin_trgm_ops` GIN indexes behind the `ILIKE '%x%'` pickers and user searches, `IndexSpec.requires_extension` skips them with a warning until v500's `pg_trgm` exists); `docs-site/docs/developer-guide/testing.md` (Python ratchet guards) — the **SQL layer** and **Query bounds** rules (what may hold SQL outside `app/db`, how to leave `baselines/sql_layer.txt`).

## Adding a schema change

1. New revision in `backend/alembic/versions/` — **idempotent SQL** (`IF NOT EXISTS`,
   `DO $$ … END $$` guards). Every existing revision follows this.
2. Update the SQLAlchemy model in `app/models/`.
3. Update the Pydantic schema in `app/schemas/` if it's exposed via API.
4. **Add a detection guard for the new version in `_detect_schema_version()`'s ladder** — a
   marker column/table/constraint unique to your revision: a probe (and a facts field) in the
   newest era module of `schema_detect/`, and an arm at the TOP of that module's `ARMS`
   (start a new era module, prepended to `LADDER`, only when a module outgrows its size cap).
   Add the revision's step to `_MODERN_CHAIN` in `tests/unit/tooling/test_schema_detection_ladder.py`.
   Skipping this silently mis-stamps untracked DBs.
5. Test both paths: `./opentr.sh reset dev` (full chain) **and** a rebuild-and-restart (applied on
   startup over an existing DB). A consistency test that replays the revision's DDL takes `ddl_session`
   (no `ddl_exclusive`): a clone of a template this runner builds, rebuilt once per schema change.

Version context: `v364_add_content_redaction`, `v365_add_prompt_shared_by`,
`v366_add_watch_sources`, `v367_add_cloud_seams`, `v369_superuser_role_invariant`
(the `role`/`is_superuser` CHECK), `v373_add_cluster_organization_id`,
`v374_add_tag_user_id` (per-user tag ownership — the one revision so far that both
backfills *and* splits rows, and that drops a pre-existing UNIQUE constraint),
`v375_add_chat_tables`, `v376_add_chat_projects` (chat projects; note its FK is ON
DELETE **SET NULL**, so deleting a project leaves its conversations ungrouped rather
than destroying them), `v377_harden_user_auth_invariants` (auth-type CHECK +
invitations), `v378_idp_group_mapping`, `v379_rename_keycloak_config_to_oidc` (a
**data-only** revision — no DDL, so its detection arm keys on the *absence* of the
retired config-key prefix), `v380_oidc_identity_columns` (`user.oidc_subject`,
`user.oidc_refresh_token`, `refresh_token.oidc_id_token`, the `auth_type` value swap,
and the removal of a duplicate CHECK that would otherwise have refused every OIDC
login), `v381_approval_state` (`user.approval_status` NOT NULL DEFAULT
`'approved'` + `approved_at`/`approved_by` + `ck_user_approval_status_valid`; its
detection arm requires **both** the column and the CHECK, because the enforcement
helpers read the column fail-safe and it is the constraint that keeps that sound),
`v382_scim_tokens` (`scim_token` table + `group_mapping`'s `source`/membership CHECKs
widened for `proxy`/`scim`), `v383_saml_auth_type` (`auth_type` CHECK
widened for `'saml'` + `user.saml_subject`, mirroring `v380`'s identity-column shape
for a fourth provider), `v384_add_chat_reasoning_content` (nullable
`chat_message.reasoning_content` — persists a provider's separately-streamed
reasoning/"thinking" text for the collapsible reasoning display; single-marker
revision, no CHECK involved), `v389_add_erasure_ledger`
(the GDPR Art. 17 ledger — note its detection arm keys on
`ck_erasure_ledger_counters_numeric` rather than on the table, because a table
without that CHECK can store the personal data the ledger exists not to retain and
therefore *should* re-run the revision), `v390_add_file_facts`,
`v391_add_recorded_date_provenance`, `v392_add_redaction_coverage`,
`v393_add_overlap_timing_columns`, `v394_add_document_tables`,
`v395_add_watch_source_file_document_id`,
`v396_add_document_chunk_redaction_cache` (all on `origin/feat/doc-ingestion`, still
unmerged; that branch has since grown to `v399` — it also carries its own `v397_backfill_document_tenancy_and_hash`,
so the number `v397` is taken twice across the two branches until one is renumbered), `v397_add_platform_super_admin_link_authorized`
(`user.platform_super_admin_link_authorized` — the escape hatch for
`account_linking.assert_provider_id_link_permitted`'s super_admin JIT-link refusal,
issue #993; chained off `v393` rather than `v394` specifically to avoid colliding
with the doc-ingestion range above — see that revision's own docstring),
`v420_add_tag_organization_id` (tenant-owned tags, issue #1050: `tag.organization_id`,
per-tenant partial unique indexes, and a move/split/merge backfill; numbered v420 to stay
clear of every range another branch had used — its detection arm keys on
`uq_tag_org_name`, created after the backfill, not on the column),
`v421_add_media_playback_path` (nullable `media_file.playback_path` — the object key of
a browser-playable AAC/M4A rendition for originals no browser decodes),
`v422_add_collection_tenancy` (tenant-owned collections, issue #1051: nullable
`collection.user_id` + `ck_collection_owner_or_org`, per-tenant partial unique indexes
replacing `UNIQUE (user_id, name)`, and a move/split/merge backfill by member-file tenant;
detection arm keys on `uq_collection_org_name`),
`v430_per_tenant_speaker_and_vocab_names` (issue #1110: stamps legacy speaker profiles,
speaker collections and vocabulary terms with their tenant where unambiguous, and makes their
unique names per user per tenant via `COALESCE(organization_id, 0)` expression indexes;
numbered v430 to stay clear of parallel branches; its stamping SQL is re-used by
`app/services/organizations/tenant_stamp_backfill.py`, so keep `STAMP_STATEMENTS`/`AMBIGUOUS_REPORT_SQL`
stable; detection arm keys on `uq_speaker_profile_user_tenant_name`, created last),
`v434_reset_unusable_pyannote_source` and `v436_lite_local_speaker_detection_to_automatic`
(both data-only, detection keyed on the ABSENCE of the rows they rewrite; v436 acts only when
`DEPLOYMENT_MODE=lite` at migration time and is a no-op on the full image, issue #1228),
`v437_add_media_processing_provenance` (nullable JSONB `media_file.processing_provenance`,
issue #1229; single-marker arm on the column),
`v438_add_speaker_correction_carryover` (`speaker_correction_carryover`: a user's speaker
correction kept by its time spans while a re-run replaces the file's speakers, issue #1233;
every FK `ON DELETE CASCADE`; single-marker arm on the table),
`v439_infer_legacy_voiceprint_suggestion_source` (data-only: stamps `speaker.suggestion_source`
on pre-`v091` rows that provably came from a voiceprint, so their canonical label survives the
2026-10-12 provenance rule; detection keyed on the ABSENCE of rows it would stamp, like v434).
`v440_add_password_last_self_changed_at` (nullable `user.password_last_self_changed_at`: the
minimum-password-age clock, set only by `PUT /users/me`; NULL = first change free; single-marker arm on the column).
`v441_add_legal_acceptance` (`legal_acceptance`: which user accepted which legal document text, keyed by
document key + SHA-256, `ON DELETE CASCADE` on the user; single-marker arm on the table).
`v442_add_media_file_takedown_origin` (`media_file.takedown_origin`: which authority holds a taken-down
or held file, issue #1253; backfills every existing hold as `platform`, adds a value CHECK and a
`BEFORE INSERT OR UPDATE` trigger that keeps the column consistent with the flags. Its detection arm
keys on the trigger, created last, not the column.)
`v443_add_takedown_notice_tables` (`takedown_notice` + `takedown_notice_file`, issue #1254: the durable record of
each legal notice and the files it covers, with a backfill that gives every file already quarantined or held a
synthetic `operator_action` notice; FKs `ON DELETE SET NULL` plus snapshot uuids so the record outlives the file,
owner and organization; detection arm keys on `ck_takedown_notice_file_outcome_at`, the last CHECK created; the
downgrade drops compliance evidence and is not executed by its test),
`v444_add_takedown_notification` (the delivery log, enum-only columns; arm keys on `ck_takedown_notification_status`),
`v445_add_organization_policy` (`organization_policy`, issues #1280/#1279: one row per organization holding the restrict-only
voiceprint/gender switches and the org redaction floor; a missing row inherits everything; `organization_id` is the PK and
`ON DELETE CASCADE`, `updated_by_user_id` is `SET NULL`; arm keys on `ck_organization_policy_floor_custom_words_array`, the last
CHECK created; the downgrade drops every organization's saved choices),
`v446_add_collection_visibility` (`collection.visibility` `organization|restricted`, issue #1275, with `ck_collection_visibility` — restricted only on an organization collection — and `ix_collection_org_visibility`; chained off `v445`; its arm also requires v445's fingerprint, and keys on the CHECK, created last).
`v447_add_content_hold` (`content_hold` + `content_hold_file`, issue #1276: organization holds on files or a whole collection; `organization_id` CASCADE, `collection_id` and both actor keys SET NULL, `ck_content_hold_reason_length` 10-2000; arm keys on `ck_content_hold_collection_scope`, created last; the downgrade DROPS every hold and its history, so it is only for a database that never placed one).
`v448_task_one_active_row_per_file_step` (issue #1185: partial UNIQUE index `uq_task_active_per_file_type` on `task (media_file_id, task_type) WHERE status IN ('pending','in_progress')`. The upgrade takes `SHARE ROW EXCLUSIVE` on `task` under a 30 s `lock_timeout` (fails with a message naming the cause rather than queueing every Celery write behind a long transaction; the caller's own `lock_timeout` is restored once the lock is held; the index build is not concurrent), first fails active rows a newer completed row of the same file and step supersedes, then keeps only the newest of any remaining active group (`superseded by <id>`, never deleting a row), then builds the index; arm keys on the index, created last; the downgrade drops the index only and does NOT reopen the rows it failed),
`v449_add_speaker_identity_source` (`speaker.identity_source`, issue #1280: records whether a name/profile link came from a person (`human`), a voiceprint (`voiceprint`, `voiceprint_link`) or is unknown (NULL, read as `human`); `ck_speaker_identity_source` added validated in the same transaction after a `SET LOCAL lock_timeout = '30s'`; the Q1 backfill marks only rows with positive evidence of a voiceprint writer, logs the stamped count and records it once in `system_settings` key `privacy.identity_source_backfill`; chained off `v448`, its detection arm sits above v448's and also requires v448's marker; the downgrade drops the constraint, the column and the record; `services/privacy/identity_reverify.py` (CLI `python -m app.scripts.reverify_identity_sources`, #1334) re-tests the `v449_backfill` stamps on today's data with predicates pinned to this migration's SQL, clears unfounded ones to NULL on `--apply`, and never stamps a NULL row),
`v450_legal_acceptance_context_and_profile_interaction` (`legal_acceptance` gains `scope` (`user` | `organization`, NOT NULL DEFAULT `user`), `organization_id` (FK `ON DELETE SET NULL`), `organization_uuid`, `user_agent`, `locale`; the plain `UNIQUE(user_id, document_key, sha256)` becomes a partial UNIQUE INDEX of the same name `WHERE scope = 'user'` beside `uq_legal_acceptance_org_doc_sha` `WHERE scope = 'organization'`, safe on a populated table because every existing row is user scope; `speaker_profile.last_interaction_at` backfilled from `GREATEST(created_at, last_embedding_update, updated_at)`; arm keys on `ck_legal_acceptance_scope` (created last) and the profile column, above v449's; rollback by image needs no downgrade; the downgrade deletes org-scope rows and duplicate user rows, keeping the oldest).
`v451_legal_acceptance_survives_user_deletion` (`legal_acceptance.user_id` `CASCADE` -> `SET NULL`, found by columns not name, re-added `NOT VALID` + `VALIDATE`; `subject_user_uuid` (backfilled, and stamped by a BEFORE INSERT trigger), `subject_erased_at`, `retain_until`; `trg_legal_acceptance_guard` pseudonymises on the FK's SET NULL (blanks IP and user agent, starts the clock from `system_settings` `legal.acceptance_retention_days`, default 2190, floor 365, never raising), refuses every other rewrite, and refuses DELETE unless `opentranscribe.legal_retention_sweep = 'on'` and `retain_until` has passed; `ck_legal_acceptance_subject`; arm keys on the trigger, the FK rule and the CHECK, above v450's; downgrade DELETES pseudonymised rows; rollback by image to 0.6.1 needs no downgrade).
`v452_add_erasure_receipt` (issue #1353: `erasure_receipt`, numbers-only counts keyed by store name, two CHECKs per JSONB map and a sha256 digest; `ledger_entry_id` `ON DELETE RESTRICT`; also `erasure_ledger.subject_file_uuid` and the `file` subject on its two CHECKs; chained off `v451`; arm keys on `ck_erasure_receipt_digest`, created last; the downgrade drops every receipt and every `file` ledger entry, and is not executed by its test).
`v453_audit_row_immutability` (audit row immutability, issue #1352: `audit_row_guard()` trigger on the protected audit tables (`BEFORE UPDATE OR DELETE` per row plus `BEFORE TRUNCATE`) refusing DELETE/TRUNCATE and UPDATE outside each table's lifecycle columns with SQLSTATE 42501, `ON DELETE SET NULL` clears of declared actor columns pass; `audit_maintenance_allowed()` honours `opentranscribe.audit_maintenance = 'on'` for the table owner only; `audit_prune(table, days)` SECURITY DEFINER with a 365-day floor over two insert-only tables; `legal_acceptance` keeps its own v451 guard and is not given the generic one. Numbered v453 on a branch; chained off `v451` until it is re-chained behind v452. Arm keys on `trg_audit_guard_erasure_ledger`, created last; downgrade drops triggers and functions, no data loss).
`v455_add_self_service_erasure_request` (issues #1354/#1355: `erasure_ledger.scheduled_for`, `cancelled_at`, `request_digest` (CHECKed sha256), `index_checked_at`; status gains `cancelled`, deferral reason gains `grace_period`; unique partial index `uq_erasure_ledger_open_self_request` (one open request per user) and `ix_erasure_ledger_due_grace`; chained after `v452` because the v453/v454 branches were built in parallel; it is re-chained at merge; arm keys on the unique index, created last; the downgrade REFUSES while a request is open and deletes `cancelled` entries).
`v456_unique_object_keys` (issue #1357: partial unique indexes `uq_media_file_storage_path`, `_thumbnail_path`, `_playback_path` (NULL and `''` ignored). NEVER BLOCKS STARTUP: it clears shared legacy thumbnail/playback keys (lowest id keeps), and if originals share a `storage_path` it skips that index, logs an ERROR and reports it at `GET /api/admin/data-integrity/storage/keys`; the migration builds inside its transaction (plain `CREATE UNIQUE INDEX`: a SHARE lock on `media_file` for the build) and the runner retries any skipped index once per process via `object_key_indexes.ensure_indexes_concurrently` (`CREATE UNIQUE INDEX CONCURRENTLY` on an AUTOCOMMIT connection, dropping an INVALID leftover first; `existing_indexes` counts only valid indexes); `python -m app.scripts.split_shared_storage_paths --apply` resolves them; arm keys on the playback index, built last; the downgrade only drops the indexes).
`v457_audit_guard_followups` (re-creates the `erasure_ledger` audit guard with `cancelled_at` and `index_checked_at` added to the lifecycle columns (v455 added them after v453 froze the list), guards `erasure_receipt` as insert-only, and adds the TRUNCATE trigger `legal_acceptance` lacked; triggers only, idempotent; detection arm keys on `trg_audit_guard_truncate_legal_acceptance` plus `index_checked_at` in the ledger trigger definition. Rule: a column an app writer UPDATEs after insert must be in the registry's `mutable_columns` AND a new revision must widen the trigger),
`v458_speaker_machine_identity_index` (issue #1328: partial index `ix_speaker_machine_identity_media_file` on `speaker(media_file_id) WHERE identity_source IN ('voiceprint','voiceprint_link')`, the filter every privacy sweep carries; `speaker.media_file_id` was already indexed (`idx_speaker_media_file_id`, v010/v120) so no second plain index. **The revision itself runs no DDL**: `CREATE INDEX CONCURRENTLY` waits on every transaction that can see `speaker`, so building it in the upgrade could hang startup. `migrations._retry_concurrent_indexes` builds it after the upgrade (once per process, every start until present) via the shared `concurrent_indexes.ensure_concurrently` (AUTOCOMMIT connection, per-statement `SET lock_timeout` = `BUILD_LOCK_TIMEOUT_SECONDS`, INVALID leftover dropped first, never raises, reports `built`/`exists`/`skipped`/`failed`; definition in `speaker_indexes.py`). `object_key_indexes.ensure_indexes_concurrently` (v456) is a thin wrapper over the same helper. A plain `alembic upgrade head` leaves the index to the next app start. The detection arm keys on the index; while it is pending an untracked DB with nothing newer is stamped v457 and v458 re-runs as a no-op (from v459 on, later rungs do not require the index), which is harmless because it has no DDL to skip. A blocked build can leave an INVALID index that the next start drops and rebuilds; the same runner also builds `ix_chat_message_citations_gin` (GIN `jsonb_path_ops` on `chat_message.citations`, #1337: `chat_indexes.py`, NO revision because it adds no column or constraint for a ladder rung to key on; `IndexSpec.method` selects a non-btree access method and a column entry may carry its operator class; it serves the `@>` probe in `chat/citation_scrub.scrub_chat_citations`)),
`v459_add_audit_outbox` (issue #1329: `audit_outbox`, the transactional outbox for governance audit events: `event_uuid` UNIQUE, `payload` JSONB, `status` `pending|sent|rejected` with `ck_audit_outbox_status` and `ck_audit_outbox_sent_at` (`sent` iff `sent_at`), partial indexes on due pending rows and on sent rows; no FKs, so a row outlives what it names until delivered; classified in `audit_protection.EXEMPT_TABLES` (a delivery queue the relay updates and prunes). Arm keys on `ck_audit_outbox_status`, created last; its rung deliberately does NOT require v458's index (`schema_detect/governance._OWN_RUNG_ONLY`), which the runner builds after the upgrade and may still be pending. The downgrade drops the table, losing any undelivered event),
`v460_add_llm_token_budget` (issue #790: `llm_token_budget`, one running token counter per `user_day` (`user_id` set, `period` `YYYY-MM-DD`) or `instance_month` (`user_id` NULL, `YYYY-MM`), both UTC; `ck_llm_token_budget_scope`/`_subject`/`_used`; `user_id` `ON DELETE CASCADE`; the `ON CONFLICT` target is the expression index `uq_llm_token_budget_counter (scope, COALESCE(user_id, 0), period)`, created after the table, and the detection arm keys on it. Written only by `services/llm_budget.py`'s conditional `UPDATE`. Numbered v460 on a branch (v459 is reserved) and chained off v458 until it is re-chained; the downgrade drops the counters, which only restarts the current day and month from zero),
`v461_add_privacy_purge_pending` (issue #1334 item 2: `privacy_purge_pending`, one row per voiceprint purge that still owes cluster-centroid document deletes: `task_id` PK (no FK, it must outlive the task row), `scope` JSONB (the `PurgeScope` payload, for the re-verify's audit event), `cluster_uuids` JSONB array, `reverify_attempts`/`last_reverify_at`; `ck_privacy_purge_pending_array` (array + object), created last, is the detection marker. Written by the purge's relational half in the SAME commit that deletes the cluster rows (`services/privacy/purge_pending.record`), narrowed after each pass, deleted by the final pass or by the `privacy.purge_reverify` beat task once the documents are measured gone. No FK, so it is outside the erasure inventory's FK closure; it holds surrogate ids only. The downgrade drops it: drain it first, any row is a centroid document still to delete),
`v462_add_speaker_identity_event` (issue #1336: `speaker_identity_event`, the append-only history of every change to a speaker's name, profile link and suggestion: `speaker_id` and `organization_id` `ON DELETE CASCADE`, `actor_user_id` `ON DELETE SET NULL` (de-attributed on erasure), closed `kind` set (`ck_speaker_identity_event_kind`, frozen copy `KINDS` pinned to the model's `EVENT_KINDS`), `voiceprint` marks rows a purge deletes and a voiceprints-off reader withholds. Written by the Session `before_flush` listener in `models/speaker_identity_event.py` from the attribution notes the `utils/speaker_identity_source` helpers leave, or by `services/speaker_identity_history.record_bulk_identity_events` for a bulk UPDATE. Own guard `trg_speaker_identity_event_guard` (registered in `audit_protection.PROTECTED_TABLES`, `app_delete=True`): UPDATE only `actor_user_id` -> NULL, DELETE only as the speaker/organization cascade (`pg_trigger_depth() > 1`) or a `voiceprint` row under `opentranscribe.voiceprint_purge = 'on'`, TRUNCATE refused, maintenance passes; arm keys on that trigger, created last. Numbered v462 on a branch, chained off v461; it may be re-chained at merge. The downgrade drops the history),
`v463_add_media_file_trash` (issue #1101: `media_file.deleted_at`, `deleted_by_user_id` (FK `ON DELETE SET NULL`, the trashed row outlives the actor), `purge_after` (stamped at trash time, so changing the window never moves a file already in the trash), `trash_origin` (`user`|`retention`; retention still hard-deletes and never writes it); `ck_media_file_trash_state` makes a half-trashed row unrepresentable. Every constraint `NOT VALID` + `VALIDATE` under `SET LOCAL lock_timeout = '30s'`; no backfill. The partial index `ix_media_file_trash_due (purge_after) WHERE deleted_at IS NOT NULL` is built after the upgrade by `migrations._retry_concurrent_indexes` (definition `trash_indexes.py`, same helper as v458) and no rung requires it. Numbered v463 on a branch (v462 is the identity-history branch's) and chained off v461 until it is re-chained. First arm of the `data_safety.py` era; keys on `ck_media_file_trash_state`, created last. Read only through `services/file_availability.py`. The downgrade DESTROYS the trash state: every trashed file becomes live again),
`v464_generalise_erasure_grace_index` (issue #1105: replaces v455's `uq_erasure_ledger_open_self_request` (unique on `subject_user_id` alone, so a scheduled member erasure collided with the same person's own request) with `uq_erasure_ledger_open_grace_subject` on `(subject_type, COALESCE(subject_user_id, 0), COALESCE(subject_organization_id, 0))` WHERE open grace period; the detection marker. v455's probe now accepts either index name, because v464 drops the old one. Downgrade refuses while an `org_member`/`organization` grace entry is open. Chained after v463; its rung is the second of the `data_safety.py` era),
`v465_add_user_hidden_media` (issue #1102: `user_hidden_media`, one row per (user, file) a user hid from their OWN views; `pk_user_hidden_media (user_id, media_file_id)` is the `ON CONFLICT DO NOTHING` target and the detection marker, `ix_user_hidden_media_media_file` serves the purge cascade; both FKs `ON DELETE CASCADE` (account deletion and purge remove the rows, a trashed file keeps them so a restored file is still hidden). A view preference, not access control: read and written only through `services/hidden_media_service.py`, capped per user at write time (`HIDDEN_MEDIA_PER_USER_CAP`) so the search `terms` exclusion stays bounded. Counted by the erasure inventory as `pg.user_hidden_media`. Third rung of the `data_safety.py` era; the downgrade drops the table, so every hidden file becomes visible again),
`v467_add_content_hold_authority` (the legal hold design notes: `content_hold.authority` (`organization`|`platform`, `NOT NULL DEFAULT 'organization'`, so every existing row is an organization's) and `organization_id` made NULLable; `ck_content_hold_authority` and `ck_content_hold_authority_org` (`(authority = 'organization') = (organization_id IS NOT NULL)`), both `NOT VALID` + `VALIDATE` under `SET LOCAL lock_timeout = '30s'`; the latter is created last and is the detection marker. A platform hold is the instance administrator's hold placed through `/api/admin/holds` without a takedown; it is an ordinary `content_hold` row, so every `hold_guard` destroy predicate covers it unchanged. The partial index `ix_content_hold_platform_active (id) WHERE authority = 'platform' AND released_at IS NULL` is built after the upgrade by `migrations._retry_concurrent_indexes` (definition `hold_indexes.py`) and no rung requires it. Numbered v467 on a branch (v466 is reserved for the organization-owner branch) and chained off v465 until it is re-chained. Fourth rung of the `data_safety.py` era. The downgrade REFUSES while any platform hold row exists, released or not),
`v469_add_media_file_audio_streams` (issue #1263: nullable `media_file.audio_streams` JSONB (ffprobe's audio tracks: `index` = the N of `-map 0:a:N`, `codec`, `channels`, `language`, `title`, `default`) and `audio_stream_index` INTEGER (the user's choice, NULL = first); no backfill, nothing rewritten. `ck_media_file_audio_stream_index` (`>= 0`, added `NOT VALID` then validated) is created last and is the detection marker. Read through `utils/audio_stream.py`. The downgrade discards the stored list and every choice. Sixth rung of `data_safety.py`),
`v470_add_requested_source_language` (issue #1263: nullable `media_file.requested_source_language` TEXT, the language forced for one reprocess run, part of the stored request that retries and recovery replay; NULL = the user's saved setting; no backfill. `ck_media_file_requested_source_language` (`auto` or 2-3 lowercase letters, added `NOT VALID` then validated) is created last and is the detection marker. Seventh rung of `data_safety.py`; the downgrade discards stored choices),
`v471_add_owner_since` (nullable `owner_since` TIMESTAMPTZ on the 13 tables `org_content_transfer` re-owns, via `models/ownership.OwnerSinceMixin`; stamped by the transfer, read as `coalesce(owner_since, <creation time>)` by the org-member erasure re-run so content handed to an erased member is not taken for a restore. No backfill. `user_group.owner_since` is added last and is the detection marker. Eighth rung of `data_safety.py`; the downgrade discards every stamp),
`v472_add_audit_outbox_line_written` (audit M8, `docs/design/audit_indexing_outbox_plan.md`: `audit_outbox.line_written BOOLEAN NOT NULL DEFAULT false`, True on a row `audit_logger.log` spooled (its audit line is already written, the relay writes none) and False on a governance row staged in a transaction (the relay writes the line after delivery); constant default, catalogue-only. The column is the detection marker; ninth rung of `data_safety.py`; the downgrade drops it, so drain the relay first), `v474_add_chat_message_source` (issue #1213: `chat_message_source` (one row per assistant message and recording it drew on, `cited` true or offered-only; `message_id` CASCADE, `media_file_id` SET NULL so a NULL row marks a destroyed source), `uq_chat_message_source_message_file` (also the by-message index), partial `ix_chat_message_source_file` (destroy lookup) and `ix_chat_message_source_orphan` (sweep); `chat_message.source_state`/`source_state_at`; backfilled from persisted citations only; `ck_chat_message_source_state` created last is the detection marker. Chained after #1393's `v473_add_service_tokens`. The downgrade drops provenance and marks, never answer text), `v468_add_organization_owner` (issue #1105: `organization.owner_user_id` NULLable, `fk_organization_owner_user` (`ON DELETE SET NULL`: an organization outlives its owner's account) added `NOT VALID` + `VALIDATE` under `SET LOCAL lock_timeout = '30s'`, created last as the detection marker. Backfill: the earliest `org:admin` membership (`created_at`, then `id`) per organization with no owner; an organization with no admin keeps NULL, and then org erase answers 409 `org_owner_required`. Read and written only through `services/organization_owner.py` (`set_owner`, the seam the managed edition also uses) and `deps_context.require_org_owner`. Numbered v468 (v466 stays unused) and chained after v467. Fifth rung of the `data_safety.py` era. The downgrade drops the column, which discards who the owners were), `v480_add_live_sessions` (issue #69, the v0.8.0 live transcription design notes: `live_session` (one row per live transcription session, `media_file_id` UNIQUE and `ON DELETE CASCADE`, `state` CHECKed to the lifecycle of the plan, `last_heartbeat_at` starts at `created_at` so the sweeper pages every state on one index), `live_session_checkpoint` (idempotent on `(live_session_id, seq)`) and `media_file.live`. Written only by `services/live/session_queries.py`; the recovery selectors exclude a live file whose session is not `ended` through `models.media.exclude_open_live_files()`. Arm keys on `ck_live_session_values`, created last; the downgrade drops the tables and the column.), `v500_add_pg_trgm_extension` (the owner's 2026-12-13 decision: `CREATE EXTENSION IF NOT EXISTS pg_trgm`, a trusted extension since PostgreSQL 13; nothing else, because the four GIN indexes `ix_media_file_filename_trgm`, `ix_media_file_title_trgm`, `ix_user_email_trgm`, `ix_user_full_name_trgm` are declared on the models and built after the upgrade by `_retry_concurrent_indexes` (`trigram_indexes.py`). Arm keys on `show_trgm`, a function the extension defines. A term under three characters has no trigram and is answered by the keyset walk. The downgrade drops the four indexes, then the extension WITHOUT `CASCADE`, so an extension something else uses is kept and the downgrade fails instead).
**Derive
the head, never trust this sentence** — `scripts/release-tests/lib/alembic-head.py`
walks the `down_revision` graph.

**Renumbering note 3 (2026-08-19) — a THIRD instance of the same fork shape.** The
document-ingestion branch (`feat/doc-ingestion`, issue #362) originally took `v393`, `v394`, and
`v395` for its three revisions (`add_document_tables`, `add_watch_source_file_document_id`,
`add_document_chunk_redaction_cache` respectively), all chained off
`v392_add_redaction_coverage`. Independently, `master` published
`v393_add_overlap_timing_columns` — also chained off `v392_add_redaction_coverage` — and that
number reached `master` first. Same mechanism as note 2: different filenames, so the merge
of `master` into this branch was clean at the file level and the fork existed only in the
`down_revision` graph. Reconciled by renumbering the document chain up one slot each
(`v393`→`v394`, `v394`→`v395`, `v395`→`v396`), since master's `v393` was already published;
`v393_add_overlap_timing_columns` itself was **not** renamed or edited. The same four places
moved per revision (filename, `revision`/`down_revision`, the detection arm here, `REVISION`
in the consistency test), plus every prose reference to the old numbers across (all of these
except `test_user_deletion_fk_coverage.py` and this file exist only on `origin/feat/doc-ingestion`,
not on `master`)
`app/tasks/document_tasks.py`, `app/services/watch_sources/document_ingest.py`,
`app/models/document.py`, `tests/unit/models/test_user_deletion_fk_coverage.py`,
`docs-site/docs/developer-guide/documents.md`, `docs/handoff/*.md`, and this file.
`v393_add_overlap_timing_columns` had **no detection-arm marker of its own** in
`_detect_schema_version()` — a pre-existing gap on `master`, out of scope for that
renumbering. It is **closed now**: `has_overlap_timing_columns` probes
`file_pipeline_timing.transcript_ready_ms` and there is a `v393` arm between `v394`'s and
`v392`'s. ⚠️ `v394_add_document_tables` still does **not** require that marker even though
`v393` is its parent on `master`, and that asymmetry is deliberate: a database migrated
from the *pre-renumbering* branch carries the document tables **without** the timing
columns, and requiring both would drop it to `v392` and re-run the entire document chain.

**Renumbering note 2 (2026-08-13) — and it happened EXACTLY the way note 1 warns.**
The `#403` RAG chain added `v389_add_file_facts` while `chore/test-suite-perf-and-quality-overhaul`
added `v389_add_erasure_ledger`, both chained off `v388_add_user_group_organization_id`.
**Git merged both files CLEANLY** — different filenames, no textual overlap — so the
20-file conflict list said nothing, and the fork existed only in the `down_revision`
graph. Reconciled by renumbering the RAG chain (v389→v390, v390→v391, v391→v392) since
the erasure ledger's number was already published on its own branch. Four places move
per revision: the filename, `revision`/`down_revision`, the detection arm here, and
`REVISION` in its consistency test.

⚠️ **A rename sweep does not finish the job.** `test_v390_migration_consistency`
asserted `down_revision == "v388_add_user_group_organization_id"` — a string that stayed
**valid** while ceasing to be **correct**, so no search for the old identifiers found it.
Only running the suite did. Likewise a live database stamped at a renumbered revision
holds a `version_num` that no longer exists: re-stamp to the common ancestor and let the
idempotent chain re-apply, which is what the ladder already computes.

**Renumbering note 1 (2026-08).** This auth-identity chain originally used v375-v381,
branched off `v374_add_tag_user_id` independently of the RAG-chat chain
(`v375_add_chat_tables`/`v376_add_chat_projects`, issue #52/#360) — both sides revised
v374, producing two heads on merge. Reconciled by renumbering the auth chain to
v377-v383 (after the chat chain) rather than renumbering chat's, since the chat chain
had already reached production. Nothing about any revision's DDL changed — only the
seven files' names and their `revision`/`down_revision` strings, and everything that
referenced them (detection arms, consistency tests, this file).

## Roles: migration URL vs runtime URL (issue #1352)

- **Two connection URLs.** `settings.MIGRATION_DATABASE_URL` (the owner; Alembic, the runner, the
  advisory lock, `app/db/migration_connection.py`) and `settings.DATABASE_URL` (runtime, `base.py`).
  They are equal unless `POSTGRES_APP_USER` is set. `alembic/env.py` takes its URL from
  `migration_database_url()`: it used to hand-build one from `POSTGRES_*` and ignored `DATABASE_URL`
  and the SSL mode. Migration engines (and only those) are built by `create_migration_engine()`
  (or `install_audit_maintenance_switch()` in `env.py`), which runs a session-level
  `SET opentranscribe.audit_maintenance = 'on'` from a pool `connect` event; never add that to
  `base.py`. Never go back to a libpq `options=-c ...` startup parameter: proxies/poolers such as
  RDS Proxy refuse connections that carry one.
- **Registry = one source of truth**: `audit_protection.py` (`PROTECTED_TABLES`, `EXEMPT_TABLES`,
  `register_protected_table` for editions). The v453 revision holds a frozen copy that
  `test_audit_protection_registry.py` compares with it. Never widen `mutable_columns` without a
  failing test that needs the column; every `ON DELETE SET NULL` column must be in
  `nullable_on_cascade` or deleting its parent fails.
- **Only the migrate step holds owner credentials under the split.** `deploy/compose/docker-compose.db-roles.yml`
  blanks `POSTGRES_PASSWORD` / `MIGRATION_DATABASE_URL` on `backend` and every worker and sets
  the API's `RUN_MIGRATIONS_ON_STARTUP=false` (dev too); `migrate` keeps them. Nothing in the
  API may connect as `POSTGRES_USER`: the password login (`auth/direct_auth.get_db_connection`)
  did, with its own psycopg2 connection, until it moved to `engine.raw_connection()`.
  Pinned by `tests/unit/auth/test_runtime_role_least_privilege.py`. The runtime-role check
  (`role_check.enforce_runtime_role`) is unchanged: it measures the connected role on the
  server and already refuses an owner/superuser runtime role when the split is requested.
- **Reconcile** (`roles.py`) runs at the end of `run_migrations()` and as
  `python -m app.db.roles reconcile`, as the owner, idempotently; it repairs a `--no-acl` restore.
  **Never `DROP ROLE`.** `role_check.py` measures the runtime role (`has_table_privilege`) for the boot
  check (backend lifespan and the Celery `worker_init`; requested-but-ineffective = exit 1) and the
  status endpoint.
- Postgres runs `ON DELETE SET NULL` as the OWNER of the referencing table, so revoking UPDATE from the
  app role does not break user or organization deletion. A BEFORE trigger still fires on that update,
  which is why the guard allows "declared columns go to NULL".

## Never hold a transaction across slow work (issue #440)

Open the session, do the database work, close it — then do the HTTP call / model inference /
file I/O. A session left open while the process does something else holds `ACCESS SHARE` on
every table it touched (which queues any `ALTER TABLE` behind it, including a migration) and
pins the VACUUM horizon for the whole cluster. 35 leaks of this shape were found and fixed;
one had a `celery-cpu-worker` connection `idle in transaction` for **48+ minutes**.

Two things keep it from coming back, and neither replaces the other:

- **`scripts/guards/audit-session-lifetime.py`** — 9 AST detectors, wired into `.pre-commit-config.yaml`
  (self-test first) and its own phase in `run-integration-tests.sh`. Allowlist entries need a
  written reason and a **stale entry fails the run**, so an exemption cannot outlive its subject.
  ⚠️ **A session opened any way `_SESSION_OPENERS` does not name is INVISIBLE to all nine
  detectors** — not under-reported, unreachable. When the chat turn was phased (`e486f948`)
  `answer_aggregation` began taking a `session_factory` instead of a `Session`, and neither
  `with session_factory() as db:` nor its `_short_session` wrapper was recognised, so that
  subsystem scored 0 findings because nothing could fire in it. Both names are in the set now.
  Adding a new way to open a session means adding its name here **and** a must-fire plus a
  must-stay-clean self-test case — then verifying by MUTATION: delete the name and the
  self-test must break. Reading the code is not verification; a name that matches nothing
  looks exactly like a clean subsystem.
- **`DB_IDLE_IN_TRANSACTION_TIMEOUT_MS`** (default 5 min, 0 disables) — the server-side backstop
  (#1381). Two layers, both on EVERY install (single-role included): (1) startup runs
  `roles.apply_idle_timeout_to_role` -> `ALTER ROLE <app role> SET idle_in_transaction_session_timeout`
  (`RESET` when 0), inside a savepoint so a host that forbids it only logs a warning; (2) the shared
  engine in `base.py` runs the same `SET` from a pool `connect` event
  (`migration_connection.install_idle_in_transaction_timeout`, the same helper pattern as the
  audit-maintenance switch), which is the fallback and also covers a role setting that lags. It is
  deliberately NOT a libpq `options=-c` startup parameter: RDS Proxy and PgBouncer reject those.
  The timeout **cannot interrupt a slow query, only an idle one**. The migration engines are
  separate and unaffected. Do not re-add `connect_args["options"]`.

`tests/integration/test_idle_in_transaction_backstop.py` proves it against a live server with
controls (same idle duration, no GUC -> survives; `pg_sleep` inside a statement is not killed), that
an app-engine session `SHOW`s the configured value on a default install, and that `ALTER ROLE`
storage is set and reset. `tests/unit/db/test_idle_in_transaction_backstop.py` asserts no startup
`options` and the connect listener.

## Request connection lifecycle (the scale foundations design notes)

1. **Auth ends its transaction.** `get_current_user` / `get_current_active_user` /
   `get_optional_current_user` call `session_utils.end_read_transaction(db, user)` (expunge,
   commit, re-add), so a handler starts with **no** connection checked out. Measure it with the
   pool (`checkedout()`), not `Session.in_transaction()`: the re-`add()` autobegins an ORM
   transaction that holds no connection.
2. **Never hold a transaction across non-DB I/O** (the section above).
3. **Overload is a 503.** Pool timeout, `DB_STATEMENT_TIMEOUT_MS` (API only, compose sets it) and
   `REQUEST_DEADLINE_SECONDS` (`request_deadline.py`) answer 503 + `Retry-After`, one log line
   (`api/overload_response.py`). A broad `except` around session use calls
   `core.db_overload.reraise_db_overload(exc)` first; `test_overload_classes_not_swallowed.py`.

## Gotchas

- **A restore is not finished until you decide which image serves it.** The backend
  migrates on startup (`run_migrations()`, below), so restarting the *previously-running*
  image over a database that was just restored to an OLDER dump silently rolls the
  backup forward — before an operator ever gets to see it in its original restored form
  (issue #610; the officially documented rollback recipe reproduced this verbatim).
  `restore_database` (scripts/lib/common.sh, shared by `opentr.sh restore` and
  `opentranscribe.sh restore` — issue #613) now reads the live database's alembic head before touching
  anything and holds the app services **stopped** on a head mismatch, printing the two
  supported next moves (`./opentranscribe.sh update --rollback`, or `--migrate-forward`
  if the forward migration is genuinely wanted). The decision is a pure function,
  `pg_restore_restart_decision` in `scripts/lib/common.sh`, tested independently of
  Docker/Postgres in `backend/tests/unit/tooling/test_restore_restart_decision.py`. This does
  **not** touch `run_migrations()` itself — normal `./opentranscribe.sh update` still
  auto-migrates exactly as before; the fix is entirely in the host-side restore/rollback
  tooling's sequencing, not the migration runner.
- **The `pg_advisory_lock(42)` guard covers the migration — keep it that way.** Fixed in
  issue #284 A1.4: `run_migrations()` takes the lock on a **dedicated `lock_engine` /
  `lock_conn`** held open across `command.upgrade()`, and the `finally` unlocks on that same
  session (`run_migrations()` in `migrations.py`: acquire near the top, `finally` unlock/close/dispose at the bottom). The bug it replaced is the reason the
  shape matters: `pg_advisory_lock` is **session-scoped**, so taking it inside a
  `with engine.connect()` block — or on a connection returned to a pool that
  `engine.dispose()` then closes — drops the lock *before* the upgrade runs, and unlocking
  from a fresh connection is a no-op because a session cannot release a lock it never held.
  Concurrent replicas then race Alembic. Pinned by
  `tests/unit/db/test_celery_reliability.py::test_lock_is_held_on_a_dedicated_connection_across_the_upgrade` (lock acquired before the upgrade, on
  `lock_conn`, with the `engine.dispose()` ordered so it cannot touch the lock engine) and
  `::test_unlock_uses_the_same_session` (no second engine for the unlock). If you refactor the runner, do not move the
  acquire into a context manager and do not introduce an `unlock_engine`.
- **The detection ladder legitimately names the pre-`v380` spellings.**
  Its probes describe the schema *as it was* at v031 and v170 (`schema_detect/legacy.py`)
  and v379's data marker is the retired config-key prefix (`schema_detect/auth_identity.py`);
  they are the only possible fingerprints for those revisions. Those two modules and
  `core/legacy_auth_env.py` are what the OIDC naming invariant
  (`tests/unit/auth/test_oidc_naming_invariant.py`) exempts on that basis.
- **A superseded revision's detection test compares chain position, not identity.**
  `assert _detect_schema_version(...) == REVISION` is only true while that revision is
  head, so each new revision silently turned its predecessor's test red (three were
  already failing that way). `tests/unit/support/_migration_detection.py:
  assert_detected_at_or_after` asserts what the test is actually for: the ladder must
  never stamp *lower* than the revision whose markers the schema carries.
- Only the **migrate step and the backend** run migrations — Celery workers do not. The
  backend's gate is `RUN_MIGRATIONS_ON_STARTUP` (`core/config.py`, default `true`, which old
  compose files rely on). Every compose chain that runs the `migrate` service sets it
  `false` on the API **except dev** (hot reload and `restart-backend` must apply a new
  revision; the second run is a no-op under the lock); `tests/unit/
  test_compose_migrate_service.py` enforces both, and that `migrate` gets the backend's
  image/build and migration-relevant env in every file and chain. With it `false`,
  readiness asserts the schema is at head and fails 503 otherwise
  (`tests/unit/db/test_readiness_schema_gate.py`). A migration failure in the lifespan calls
  `SystemExit(1)`; the container aborts rather than serving a half-migrated schema.
- **The advisory-lock wait is bounded** (`MIGRATION_LOCK_TIMEOUT_S`, default 900 s, `0` =
  forever). `_acquire_migration_lock` polls `pg_try_advisory_lock(42)` every 2 s, logs the
  holder (pid/app/state from `pg_locks` + `pg_stat_activity`) on the first miss and progress
  every 30 s, and raises `MigrationLockTimeoutError` at the deadline (migrate step exit 3).
  `lock_timeout` DOES apply to `pg_advisory_lock` (measured on postgres 17.5); the poll loop
  is kept for the progress/holder logging and because it needs no session GUC through a
  pooler. Real-Postgres tests: `tests/unit/db/test_migration_lock_timeout.py`.
- **Migrate step exit codes are a contract** (compose and Job controllers only see them):
  `0` ok, `1` migration failed, `3` lock timeout, `4` database unreachable within
  `DB_STARTUP_WAIT_S`. It lives in `app/startup/` (not here) because it also seeds via
  `app.initial_data`, which `app.db` may not import (import-linter layers contract).
- **Paths that skip `depends_on`** (`compose start`, `up --no-deps`) do not run the
  migrate service. `scripts/lib/common.sh:compose_run_migrate` runs it explicitly (restore
  calls it before restarting the app); `opentranscribe.sh:perform_phased_restart` checks its
  `up` and prints the migrate log on failure.
- `_repair_skipped_v230()` runs after every successful migration — a permanent post-hook that re-runs v230's idempotent `upgrade()` (via `ScriptDirectory` + `Operations.context`) for DBs upgraded through the pre-linearisation v250→v270 branch. Don't remove it; `alembic.versions` is not importable.
- `Base` deliberately has **no `naming_convention`** — adding one would rename existing
  constraints, i.e. an unintended schema change.
- The runner widens `alembic_version.version_num` to `VARCHAR(128)` on every start because
  this project's revision IDs are long descriptive names, not hashes.
- Wrong-DB symptoms ("relation does not exist") almost always mean the stack was started
  with bare `docker compose` instead of `./opentr.sh start dev`. Relaunch before debugging.

## Startup work and replicas (the lifespan audit)

Every step of `app/main.py`'s lifespan is one of: in the migrate step, elected once per boot
window (`utils/boot_once.run_once_per_boot`, Redis `SET NX EX`, fails open), dispatched to
Celery, or deliberately per process. Add a new startup step to this table with its decision.

| Step | Decision | Why |
|---|---|---|
| `configure_api_threadpool`, `_validate_production_secrets` | per process | process-local state / config check |
| `run_migrations()` (+ v230 repair, concurrent index retries, role reconcile, idle timeout) | migrate step; lifespan only when `RUN_MIGRATIONS_ON_STARTUP=true` | schema is once per deploy; lock-bounded either way |
| `init_db` seed | migrate step; lifespan inline when self-migrating, else elected (`seed_initial_data`) | the elected fallback covers a Job that only ran `alembic upgrade head` |
| `_enforce_database_role_or_exit`, `_log_tenancy_mode_at_startup`, `_log_password_blocklist_status` | per process | checks/logs this process's own role and config |
| `_register_chat_usage_hook`, PII / reranker warm-ups | per process | in-memory registries and models |
| `ensure_indices_exist` (creates `speakers_v5` through `ensure_speaker_index_v5`, then `ensure_alias_on_v5`) | per process | idempotent no-ops once present; a replica that loses the create race (`resource_already_exists_exception`) reads the winner's `_meta` back, and the alias move is one atomic `_aliases` request, so every replica ends on the same index. A fresh install creates only `speakers_v5`; an upgraded one keeps its legacy index for the voiceprint upgrade to read |
| `check_and_repair_indices` + chunk index repair | elected (`opensearch_repair_indices`) | expensive, shared cluster state |
| speaker profile sync | elected dispatch to Celery | |
| derived-cache retention PUT | per process | one idempotent PUT re-reading the admin setting |
| legacy derived/audio cache reclaims | elected (`legacy_cache_reclaim`) | list+delete bucket objects; check-then-set flags |
| `_clear_stale_task_state` | elected (concurrency audit M4) | |
| `_setup_minio` bucket create/CORS/lifecycle/public-policy sweep, quarantine backfill | elected (`media_bucket_setup`) | shared bucket |
| presign identity (`ensure_presign_identity`) | per process | memoized in-process; each replica signs with it |
| startup recovery dispatch | elected (`startup_recovery_dispatch`) | the task lock stops overlap, not a second run after the first |
| search maintenance, availability reconcile, tag tenant repair, neural bootstrap | elected | |
| thumbnail migration / backfill, imohash recompute dispatches | elected (`thumbnail_migration_dispatch`, `imohash_recompute_dispatch`) after their done-flag checks (`thumbnail_webp_migration_done`, `thumbnail_backfill_done`, the imohash flag) | each walks the library once, then sets its flag (scale plan 5.2) |
| embedding normalization dispatch | elected (concurrency audit M12) | |
| voiceprint upgrade detection (`_run_voiceprint_upgrade_detect`) | elected (`voiceprint_upgrade_detect`) | reads v5 `_meta.migrated_from` and the legacy indices; `create_run_if_absent`'s one-open-run index makes a second asker read the first run; only a new run gets a step |

Pinned by `tests/unit/startup/test_startup_elections.py`.
