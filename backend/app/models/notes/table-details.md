# Per-table notes

Detail moved out of `backend/app/models/CLAUDE.md`.

- `speaker.py`: `Speaker`, `SpeakerProfile`, `SpeakerCollection(Member)`, `SpeakerCluster(Member)`,
  `SpeakerMatch`, `SpeakerCannotLink`, `SpeakerProfileBlacklist`, `SpeakerCorrectionCarryover`
  (`v438`, a correction held by its time spans across a re-run, #1233). The last three are not
  re-exported from `__init__.py`: import them from `app.models.speaker`.
- `group.py`: `UserGroup`, `UserGroupMember`, `GroupMapping` (`v378`). `MAPPING_SOURCES` /
  `MEMBERSHIP_SOURCES` are the CHECK bodies' single source of truth; `v382` added `proxy` and `scim`.
  `user_group_member.source` ∈ `manual|scim|ldap|oidc|proxy`, default `manual` (the default is the
  backfill). `MEMBERSHIP_SOURCES_PROTECTED` (`manual`, `scim`) is never removed or converted by a
  directory pass; the SCIM router removes only `scim` rows. Whoever wrote the row owns it.
  `sharing.py` holds `CollectionShare`: sharing is per collection, never per file;
  `PermissionService.get_accessible_file_ids_subquery` turns grants into a file-id set (and applies
  the org gate).
- `invitation.py`: `UserInvitation`, `EmailVerificationToken` store a SHA-256 hash of the token,
  single-use and expiring. `scim_token.py` (`v382`) stores the SHA-256 digest of the bearer token;
  `created_by` is `ON DELETE SET NULL` so provisioning survives the issuing admin.
- `refresh_token.py`: **a row here IS a session** (`last_activity_at`, `absolute_expires_at`,
  encrypted `oidc_id_token`; `v377`/`v380`). No second session store.
- `prompt.py`: `SummaryPrompt` plus `UserSetting`. A note template IS a `SummaryPrompt`:
  `envelope_version` (NULL = user-authored; set = curated, promises the six envelope keys) and
  `prompt_text_sha256` (restamped by the `prompt_text` validator on every ORM write; a bulk `UPDATE`
  bypasses it, so never bulk-update `prompt_text`).
- `pipeline_timing.py`: every `*_ms` column is epoch **milliseconds**. `pipeline_stage_record.py`
  (`v478`, #1171): one narrow row per stage run, `file_id` `ON DELETE CASCADE`, written in one batch by
  `services/transcription/pipeline_stage_record_service.py` from the Redis buffer `core/stage_records.py`;
  the waterfall is `services/transcription/pipeline_timing_queries.py:stage_waterfall_page` (keyset
  on `(started_at, id)`). The realtime factor is computed in the query, never stored.
- `model_licence_acceptance.py` (v481, D15): one imported line of the engine's
  `<models>/engine/licences/acceptances.jsonl`; which models need acceptance is the manifest's
  `[sets.<name>.acceptance]`; SQL only in `services/local_models/licence_acceptance_queries.py`.
  `accepted_by_user_uuid` is a surrogate id with no FK: deleting an account must not delete the
  evidence of a licence acceptance.
- `voiceprint_upgrade.py` (`v479`): `VoiceprintUpgradeRun`, `VoiceprintUpgradeItem`,
  `SpeakerIdentityReview`; at most one open run (partial unique index). Every statement is in
  `services/voiceprint_upgrade/repository/`; closed vocabularies and CHECK literals are
  `services/voiceprint_upgrade/vocab.py`. `confidence` and `quality` are **raw cosine**.
  `SpeakerProfile.voice_state` (`ok` | `needs_sample`) is written only by
  `services/speakers/profile_embedding_service.py:update_profile_embedding`.
- `live_session.py` (`v480`, #69): `LiveSession`, `LiveSessionCheckpoint`, one `media_file` per
  session (`media_file.live`); the row, not the token's `exp`, says whether a session is alive. SQL in
  `services/live/session_queries.py`.
- `llm_task_assignment.py` (`v490`): which of a user's connections serves one `LLMTask`;
  `UNIQUE (user_id, task)`, both FKs CASCADE. SQL in `services/llm/llm_task_queries.py`.
  `user_llm_settings` also carries runtime health (`last_used_at`, `last_error_at`,
  `last_error_code`) and non-secret `provider_options` JSONB (`v491`); `usage_event.llm_config_id`
  (`v492`, `SET NULL`). `UserLLMSettings.is_enabled` (`v495`, default true) is distinct from
  `is_active` (the exclusive default mirror, #607): a disabled connection is skipped by the per-task
  resolver, refused as default (`NOT_FOUND`, never a system fallback) and as a conversation pin, and
  cannot be made default (409) nor switched off while it is the default (409).
- `MediaFile.source_kind` (`v494`): `NULL` = an upload, `import` = a transcript with no media
  (`core/media_origin.py` holds the values, the `no-media/` storage prefix and the content type).
  Imported files are refused by reprocess, waveform, download, playback and the storage seam.
- `organization.py`, `usage_event.py`: cloud-edition seam tables, empty in self-host. Authorization
  reads `OrganizationMembership`, never the token's org claim alone.
- `chat.py`: `ChatConversation.project_id` is nullable (NULL = ungrouped, all pre-`v376`) and its FK
  is **ON DELETE SET NULL, not CASCADE**: deleting a project must leave its conversations. The
  relationship uses `passive_deletes=True` and deliberately NOT `delete-orphan`.
  `ChatProject.default_scope` / `has_scope` mirror `ChatConversation.scope`.
- `file_facts.py` (`v390`): a 1:1 sidecar on `media_file` for deterministic ingest artifacts (#383):
  `facts`, `digest`, `keyphrases` JSONB plus `generator_version` / `source_fingerprint`. A sidecar
  because `media_file` is ~95 columns loaded whole by every gallery page. Its FK is the schema's one
  deliberate `ON DELETE CASCADE` on a derived row, **named explicitly** so the ORM declares what
  Postgres enforces.
- `erasure.py` (`v389`, #442): `ErasureLedgerEntry`, one row per GDPR Art. 17 request. **Its schema
  is a security control**: no free-text column (every textual column is a short CHECK-constrained
  enum) and `counters` JSONB behind `ck_erasure_ledger_counters_numeric` rejecting any non-number,
  because a ledger holding the personal data it records destroying is not erasure.
  `subject_user_id` / `subject_organization_id` are deliberately not foreign keys (a `SET NULL` would
  erase the key the reconciliation sweep needs). Rationale: `app/services/CLAUDE.md`.

## Misc column facts

- **Two "email verified" concepts**: `user.email_verified` = this deployment mailed the address and
  the holder came back (gates local login when `require_email_verification` is on);
  `ExternalIdentity.email_verified` (`auth/external_sync.py`) = an IdP's assertion, gating
  email-match linking.
- **Nullable-and-un-backfilled is deliberate** on `refresh_token.last_activity_at` /
  `absolute_expires_at` and `user.password_changed_at`: NULL means "not recorded", not "expired", so
  an upgrade signs nobody out and forces no password change.
- `MediaFile.status` is annotated non-Optional but `nullable=True` (legacy DDL); the kwarg drives DDL.
- `MediaFile.processing_provenance` (JSONB, `v437`, #1229) is `deferred=True`. Never assign it through
  the ORM; the only writer is `services/files/file_provenance.py:record_stage` (an atomic
  `jsonb_set`), and an ORM assignment would overwrite a concurrent stage's entry.
- `TranscriptSegment.text` always holds the **original** text; `redactions`/`toxicity` are cached
  detection spans applied as a read-time transform.
