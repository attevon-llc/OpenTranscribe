# backend/app/models — SQLAlchemy 2.0 ORM models

## Purpose

Table/relationship definitions only. Queries live in `app/utils/db_helpers.py` and
`app/services`; Alembic (`backend/alembic/versions/`) — not these files — is the schema
authority. See `backend/app/db/CLAUDE.md`.

## Key files

- `media.py`: `MediaFile` (and `exclude_open_live_files`); its child tables have their own modules:
  `transcript_segment.py`, `comment.py`, `task.py` (`Task`, `TASK_ACTIVE_INDEX`), `analytics.py`.
  `FileStatus` is imported from `app.core.enums`, never from a model module. Cross-module
  `Mapped["X"]` annotations need `TYPE_CHECKING` imports; the relationship strings resolve through
  the mapper registry, so `__init__.py` must import every model module.
- `speaker.py`: `Speaker`, `SpeakerProfile`, `SpeakerCollection(Member)`, `SpeakerCluster(Member)`,
  `SpeakerMatch`, `SpeakerCannotLink`, `SpeakerProfileBlacklist` and `SpeakerCorrectionCarryover`
  (`v438`, a correction held by its time spans across a re-run, issue #1233). The last three are
  **not re-exported** from `__init__.py` — import them from `app.models.speaker`.
- `tag.py` (`Tag`, `FileTag`) and `collection.py` (`Collection`, `CollectionMember`).
- `group.py` — `UserGroup`, `UserGroupMember`, and (since `v378`) `GroupMapping`.
  `MAPPING_SOURCES` / `MEMBERSHIP_SOURCES` are the CHECK bodies' single source of truth
  (`*_SQL` built from the tuples); `v382` widened both to add `proxy` and `scim`.
  `sharing.py` holds `CollectionShare`. Sharing is per *collection*, never per file;
  `PermissionService.get_accessible_file_ids_subquery` is the single query that turns those
  grants into a file-id set (and applies the org gate).
- `user.py` — `role ∈ {user, admin, super_admin}` is the **sole authorization truth**;
  `is_superuser` is a derived mirror kept in sync on every write and enforced by a DB CHECK
  (migration v369). Never set it independently of `role`. `auth_type` is likewise
  CHECK-constrained (`v377`, value set swapped by `v380`).
- `invitation.py` — `UserInvitation` and `EmailVerificationToken`. Both store a **SHA-256 hash**
  of the token, never the token; both are single-use and expiring.
- `scim_token.py` — `SCIMToken` (`v382`): one row per provisioning integration, storing the
  **SHA-256 digest** of the bearer token and never the token. `created_by` is
  `ON DELETE SET NULL` so provisioning survives the issuing admin's departure.
- `refresh_token.py` — **a row here IS a session.** `last_activity_at` (idle),
  `absolute_expires_at` (hard ceiling, carried forward through rotation, never recomputed) and
  `oidc_id_token` (encrypted, for RP-initiated logout) were added by `v377`/`v380`. There is no
  second session store — a Redis `SessionManager` existed with zero call sites and was deleted
  rather than wired up.
- `system_settings.py` — the key/value table behind admin-tunable config. Coded defaults live in
  `core/constants.py` (`DEFAULT_*`), **not** in `.env`.
- `prompt.py` — `SummaryPrompt` plus `UserSetting`, the per-user key/value settings store. A note template IS a `SummaryPrompt` (no second entity): `envelope_version` (NULL = user-authored, output stored as written; set = curated, promises the six envelope keys) and `prompt_text_sha256` (restamped by the `prompt_text` validator on every ORM write; a bulk `UPDATE` bypasses it, so never bulk-update `prompt_text`).
- `pipeline_timing.py` — `FilePipelineTiming`; every `*_ms` column is epoch **milliseconds** so
  durations are plain subtraction.
- `pipeline_stage_record.py` — `PipelineStageRecord` (`v478`, issue #1171): one narrow row per
  stage run (Python stages and the engine's `stage_timings`), `file_id` `ON DELETE CASCADE`.
  Written in one batch by `services/pipeline_stage_record_service` from the Redis buffer
  `core/stage_records`; the waterfall is `pipeline_timing_queries.stage_waterfall_page`
  (keyset on `(started_at, id)`). The realtime factor is computed in the query, never stored.
- `model_licence_acceptance.py` — `ModelLicenceAcceptance` (v481, D15): one imported line of the
  engine's `<models>/engine/licences/acceptances.jsonl`. Which models need acceptance and which
  licence version is current is the manifest's (`[sets.<name>.acceptance]`); SQL only in
  `services/local_models/licence_acceptance_queries.py`. `accepted_by_user_uuid` is a surrogate id
  with no FK: deleting an account must not delete the evidence of a licence acceptance.
- `voiceprint_upgrade.py` — `VoiceprintUpgradeRun`, `VoiceprintUpgradeItem`, `SpeakerIdentityReview`
  (`v479`, Wave E): the durable state of the v3/v4 to community-1 voiceprint upgrade. At most one
  open run (partial unique index). Every statement over them is in
  `services/voiceprint_upgrade/repository.py`; the closed vocabularies (and the CHECK literals)
  are `services/voiceprint_upgrade/vocab.py`. `confidence` and `quality` are **raw cosine**.
  `SpeakerProfile.voice_state` (`ok` | `needs_sample`) is written only by
  `profile_embedding_service.update_profile_embedding`.
- `live_session.py` — `LiveSession`, `LiveSessionCheckpoint` (`v480`, issue #69): one row per live
  transcription session, one `media_file` per session (`media_file.live`). `state` is the lifecycle
  of the v0.8.0 live transcription design notes (`STATES`; the row, not the token's `exp`, says whether
  a session is alive). All SQL is `services/live/session_queries.py`.
- `llm_task_assignment.py` — `LLMTaskAssignment` (`v490`): which of a user's connections serves one `LLMTask`;
  `UNIQUE (user_id, task)`, both FKs `ON DELETE CASCADE`, so a deleted connection leaves no dangling pointer.
  SQL only in `services/llm_task_queries.py`. `user_llm_settings` also carries runtime health
  (`last_used_at`, `last_error_at`, `last_error_code`, a closed `LLMErrorCode` set) and the non-secret
  `provider_options` JSONB (`v491`); `usage_event.llm_config_id` (`v492`, `SET NULL`) says which connection served an LLM event.
- `user_llm_settings.py` `UserLLMSettings.is_enabled` (`v495`, NOT NULL, default true): the connection's on/off switch, distinct from `is_active` (the exclusive default mirror, #607). A disabled connection is skipped by the per-task resolver (an assignment to it falls back to the default), is refused as the default (`NOT_FOUND`, never a system fallback) and as a conversation pin, and cannot be made the default (409) nor be switched off while it is the default (409).
- `media.py` `MediaFile.source_kind` (`v494`): `NULL` = an upload, `import` = a transcript with no media (`core/media_origin.py` holds the values, the `no-media/` storage sentinel and the content type). Imported files are refused by the reprocess, waveform, download and playback surfaces and by the storage seam.
- `organization.py`, `usage_event.py` — cloud-edition seam tables; empty in self-host.
  Authorization reads `OrganizationMembership`, never the token's org claim alone.
- `chat.py` — `ChatProject`, `ChatConversation`, `ChatMessage`. `ChatConversation.project_id`
  is **nullable** (NULL = ungrouped, which is every conversation created before `v376`) and its
  FK is **ON DELETE SET NULL, not CASCADE** — deleting a project must leave its conversations
  behind. The relationship therefore uses `passive_deletes=True` and deliberately NOT
  `delete-orphan`. `ChatProject.default_scope` / `has_scope` mirror `ChatConversation.scope` so
  the resolver reads either shape without a second code path.
- `file_facts.py` — `FileFacts` (`v390`), a **1:1 sidecar** on `media_file` holding the
  deterministic ingest artifacts (#383 Phase 2): `facts`, `digest`, `keyphrases` JSONB plus
  `generator_version` / `source_fingerprint` lifecycle state. A sidecar rather than columns on
  `media_file` because that row is ~95 columns and is loaded whole by every gallery page,
  while these have two readers — and because Stage 3 needs a narrow "which digests are stale"
  scan. Its FK is the schema's one deliberate `ON DELETE CASCADE` on a derived row, and it is
  **named explicitly** so the ORM declares the object Postgres actually enforces.
- `erasure.py` — `ErasureLedgerEntry` (`v389`, issue #442): one row per GDPR Art. 17
  erasure request. **Its schema is a security control, not a convenience.** It has no
  free-text column at all (every textual column is a short CHECK-constrained enum) and
  `counters` is JSONB behind `ck_erasure_ledger_counters_numeric`, which rejects any
  value that is not a JSON number — because a ledger holding the personal data it
  records the destruction of is not erasure. `subject_user_id` /
  `subject_organization_id` are **deliberately not foreign keys**: they name the rows
  being destroyed, and a `SET NULL` would erase the only key the reconciliation sweep
  has. Full rationale in `app/services/CLAUDE.md`.
- `__init__.py` — the canonical import surface. A new model must be added here.

## Conventions / patterns

- SQLAlchemy 2.0 typed declarative: `Mapped[...]` + `mapped_column(...)`. `Base` lives in
  `app/db/base.py` and intentionally has **no `naming_convention`** — adding one would rename
  every existing constraint, i.e. a schema change.
- **Hybrid ID system**: integer `id` for PKs/FKs/joins; an indexed UUIDv7 `uuid`
  (`app/utils/uuid7.py`, time-ordered for B-tree locality) is the *only* identifier exposed
  through the API.
- Enums come from `app/core/enums.py`; no model module re-exports one.
- Cross-module model imports go under `if TYPE_CHECKING:` with string relationship targets.
- Tenancy: nullable `organization_id` FK (NULL = personal) on user-owned tables. Filter through
  `utils/db_helpers.apply_tenant_scope` or `services/tenant_scope.context_scope_criterion` — never by hand.
- Secrets are stored in `encrypted_*` columns via `app/utils/encryption.py` (AES-256-GCM).

## Gotchas

- **Two FKs to the same table require an explicit `foreign_keys=` on BOTH sides**, or mapper
  configuration crashes at import time and the whole app fails to start. Current cases:
  `MediaFile.user_id`+`quarantined_by`, `SummaryPrompt.user_id`+`shared_by`,
  `CollectionShare.shared_by_id`+`target_user_id`, `WatchSource.user_id`+`created_by`,
  `AuthConfig.created_by`+`updated_by`, `SpeakerMatch.speaker1_id`+`speaker2_id`.
- **`Tag` belongs to a TENANT, and `Tag.name` is NOT unique** (`v374_add_tag_user_id`, then
  `v420_add_tag_organization_id`, issue #1050). Three kinds: **system** = `user_id IS NULL AND
  organization_id IS NULL` (the seeded `Important`/`Meeting`/`Interview`/`Personal`, in every
  tenant); **personal** = `organization_id IS NULL`, `user_id` = owner; **organization** =
  `organization_id` set, shared by every member, `user_id` = creator (attribution only, and
  NULL once that account is gone — so `user_id IS NULL` alone does **not** mean system; use
  `tag_scope.is_system_tag` / `system_tag()`). Uniqueness is one partial unique index per
  kind: `uq_tag_user_name` `(user_id, name)` personal, `uq_tag_org_name`
  `(organization_id, name)`, `uq_tag_system_name` `(name)`. Consequences: **never look a tag
  up by name alone** — scope by tenant (`tag_scope.owned_or_system(user_id,
  organization_id)`, ordered `tenant_first()` so a tenant row beats the system row) or join
  through `FileTag`; a tag created in a background task goes in the **file's** tenant
  (`MediaFile.organization_id`), credited to the file owner; and a merge never crosses
  tenants except *into* a system tag (`tag_operations.TagTenantMismatchError`). User deletion
  deletes personal tags and de-attributes org tags (`admin._delete_user_owned_records`,
  `gdpr_erasure_steps._delete_owner_scoped_rows`); `erase_organization` deletes the org's
  tags, because `tag.organization_id` is a plain FK.
- **`ContentHold` / `ContentHoldFile`** (`v447`, issue #1276, `models/content_hold.py`) are an
  ORGANIZATION's holds: scope `file` or `collection`, active while `released_at IS NULL`, released
  never deleted. `organization_id` CASCADEs, `collection_id` and both actor keys SET NULL (the
  hold outlives its collection and its admins as history). `reason` / `matter_ref` are
  administrator text: never in an audit event, a socket message or a file response. The
  platform's own hold is still `media_file.legal_hold`, and the question "is this file held by
  anyone" is `services/hold_guard` and nowhere else (`tests/unit/tooling/test_hold_guard_single_source.py`
  fails on a new reader of the flag). A collection hold lists its files in `content_hold_file`,
  and a file added later is covered by the `after_insert` listener on `CollectionMember` at the bottom of `models/content_hold.py` (every path that adds a member inserts one, so none can forget).
- **`Collection` belongs to a TENANT** (`v422_add_collection_tenancy`, issue #1051). **personal**
  = `organization_id IS NULL`, `user_id` = owner; **organization** = `organization_id` set,
  shared by every member of the org (members are editors, the creator and org admins are
  owners — `collection_visibility.collection_permission_ranks`), `user_id` = creator, NULL once
  that account is gone (`ck_collection_owner_or_org` keeps a personal row owned). Names are
  unique per tenant (`uq_collection_user_name` personal, `uq_collection_org_name`). Create in
  the request's tenant (`ctx.org_id`), or on background paths the **file's** tenant; scope any
  "the caller's collections" lookup with `PermissionService.collection_tenant_pred(user_id,
  org_id)`, never `Collection.user_id == uid` alone; and never put a file into a collection
  of another tenant. User deletion/erasure deletes personal collections and de-attributes
  org ones; `erase_organization` deletes the org's.
- **`user.oidc_subject` is an OIDC `sub`, which is unique only per ISSUER.** The UNIQUE index on
  it is sound only while exactly one provider is configured; multi-provider means keying on
  `(iss, sub)`. The old column name asserted a global identifier, which is why `v380` renamed it
  rather than leaving it alone.
- **Two different "email verified" concepts, do not conflate them.** `user.email_verified` is
  proof that *this deployment* mailed the address and someone holding it came back — it gates
  local login when `require_email_verification` is on. `ExternalIdentity.email_verified`
  (`auth/external_sync.py`) records an *IdP's assertion* about an address and is what gates
  email-match account linking.
- **Nullable-and-un-backfilled is a deliberate pattern on the auth columns.**
  `refresh_token.last_activity_at` / `absolute_expires_at` and `user.password_changed_at` all
  treat NULL as "not recorded" rather than as "expired", so an upgrade does not sign everyone out
  or force every account through a password change.
- **`user_group_member.source`** ∈ `manual` | `scim` | `ldap` | `oidc` | `proxy` (`v378`,
  widened by `v382`), defaulting to `manual` — so the default *is* the backfill.
  `MEMBERSHIP_SOURCES_PROTECTED` (`manual`, `scim`) is never removed and never converted by a
  directory pass; the SCIM router likewise only removes `scim` rows. Whoever wrote the row
  owns it.
- **`Task`: one ACTIVE row per `(media_file_id, task_type)`** (`v448`, issue #1185, partial unique index
  `TASK_ACTIVE_INDEX`; file-less rows are exempt). Four writers meet it and each takes the conflict
  deliberately, never with a bare `except IntegrityError`: `services/jobs/task_status.create_task_record` supersedes the
  file's older active row of the step (`superseded by <new id>`) in the insert's transaction and retries a
  lost race, `update_task_status` and the false-positive reset go through
  `task_row_supersede.reopen_if_slot_free` (a finished row is not reopened beside a newer active one, nor under a newer completed one the sweep would fail again; the UPDATE runs in a SAVEPOINT so a lost race rolls back only itself), and
  `task_row_supersede.resolve_superseded_task_rows` is the health-check sweep. Match the violation with
  `is_active_row_conflict`, which tells it from the primary key and foreign keys.
- `MediaFile.status` is annotated non-Optional but declared `nullable=True` — intentional
  (legacy DDL); the annotation and the kwarg are allowed to disagree, the kwarg drives DDL.
- `MediaFile.processing_provenance` (JSONB, `v437`, #1229) is **`deferred=True`**: the gallery
  loads the row whole and never reads it. Never assign it through the ORM; the only writer is
  `services/file_provenance.record_stage` (an atomic `jsonb_set`), and an ORM assignment would
  overwrite a concurrent stage's entry.
- `MediaFile.is_quarantined` (DMCA/abuse takedown) is **independent of** `status`;
  `pre_quarantine_status` restores the prior value on release. A takedown never deletes rows.
  `takedown_origin` (`platform` | `organization`, v442, issue #1253) records WHO holds the file:
  an organization administrator can release only what an organization placed. Written by
  `takedown_service` only; a trigger keeps it consistent with the two flags (held with no origin
  reads as `platform`, nothing held means NULL), so a fixture that sets `is_quarantined` directly
  still produces the fail-closed value. The authority rules live in `services/takedown_authority.py`.
  **A release wipes these live columns** (`quarantine_reason`, `quarantined_at`, `quarantined_by`); the
  durable history is `takedown.py` (`TakedownNotice` / `TakedownNoticeFile` / `TakedownNotification`, issue
  #1254), written in the same transaction as the flags by `services/takedown_notice_service`. Its FKs are
  `SET NULL` with snapshot uuids beside them on purpose (CASCADE would delete the evidence with the file,
  NO ACTION would block a purge), it has no column for a requester's name or contact, and a notice's own
  status is derived from its links, never stored.
- `TranscriptSegment.text` always holds the **original** text; `redactions`/`toxicity` are
  cached detection spans applied as a read-time transform.
