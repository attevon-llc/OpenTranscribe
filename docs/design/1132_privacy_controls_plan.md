# #1132 privacy controls: consent records, profile lifecycle, retention, export and data subject requests. Plan

Status: **PLAN ONLY.** Nothing here is implemented. Written 2026-12-09 against
`integration/dec-next` @ `ed0a6a898` (alembic head `v496_replace_unserved_local_models`; lane L566
on `fu/l566` adds `v497_seed_search_chunk_settings`). Line numbers drift: search for the quoted
symbol rather than trusting a number.

Issue: [#1132](https://github.com/attevon-llc/OpenTranscribe/issues/1132) (`epic:compliance`).
Reused: [#796](https://github.com/attevon-llc/OpenTranscribe/issues/796) (account export: this plan
builds it; the export lane closes both). Builds on the shipped v0.6.0 privacy layer, see
`docs/design/v060_privacy_controls_plan.md` (its D6 and D9 say what #1132 adds) and
`docs-site/docs/developer-guide/privacy-controls-internals.md`.

**Nothing in this plan, and none of the templates it asks for, is legal advice. Every template is
marked "Template, not legal advice; counsel to review".**

## 0. Owner rulings this plan follows (2026-12-09)

1. Build #1132 before the December release. Phase 1 [US], Phase 2 [BOTH] and **the Phase 3 [EU]
   items that are app features** are in scope, inside the open-source core (app, database,
   backend, frontend):
   - consent withdrawal with the same UX as granting it, and withdrawal deleting the voiceprints;
   - explicit GDPR Art. 9 consent wording and versioned notices, as templates;
   - records-of-processing (RoPA) and DPIA templates, as docs;
   - data subject requests (access/export, erasure, rectification, restriction, objection) handled
     in-app with a request log;
   - lawful-basis and purpose fields on the consent record;
   - an **EU-strict** preset and a **US-biometric** preset next to the self-hosted default preset,
     all in the one privacy-policy settings layer.
2. **Self-hosted: every feature defaults ON for full capability.** Cross-recording speaker ID,
   voiceprints and gender inference stay on. Do **not** flip the gender default. Every privacy and
   compliance control exists and works, and each is **off or permissive by default**. A preset
   switches the right ones on in one step.
3. Out of scope, stays in the private `opentranscribe-cloud` repo: anything only about operating a
   paid hosted offer (EU data region, EU representative, transfer mechanisms, platform-level
   enforcement, per-region or per-tier forcing). This plan adds the seams so that repo can add them
   through the same settings layer without a rewrite (section 5.4).
4. One privacy-policy settings layer: one settings module, one admin screen, one API, DB-backed
   `SystemSettings` with coded defaults in `backend/app/core/constants.py`.

## 1. Audit: what already exists

Status key: **done** (evidence), **partial** (what is missing), **missing**.

| # | Requirement | Status | Evidence / what is missing |
|---|---|---|---|
| 1 | R1. Consent record (who, when, notice version, purpose) checked before any embedding is generated or stored | **partial** | Per-file state only: `media_file.voiceprint_consent` (`unspecified`/`granted`/`declined`), `voiceprint_consent_at`, `voiceprint_consent_by_user_id` (`backend/app/models/media.py:397-403`, migration `v454_add_media_file_voiceprint_consent`), enforced as the "file" layer (`services/privacy/policy.py:359` `_file_consent_allows`) and by `privacy.voiceprint_upload_consent_required` (`core/constants.py:678-682`). Extension seam `services/privacy/consent.py` (hooks; "Core ships no consent record", `:3-5`). **Missing:** a record table with notice key/version/hash, purpose, lawful basis, method; any profile-level consent; history of grant/withdraw |
| 2 | R1. Instance-wide and per-user switch for cross-recording speaker identification | **done** | Instance `privacy.voiceprint_matching_enabled` (`core/constants.py:669`), organization `organization_policy` (v445), user `privacy_voiceprint_matching_enabled` (`constants.py:709`); routes `GET/PUT /api/privacy/me`, `GET/PUT /api/admin/privacy-policy` (`api/endpoints/privacy.py:183-297`); UI `UserPrivacyCard.svelte`, `InstancePrivacyCard.svelte`, `OrgPrivacyPolicyPanel.svelte` |
| 3 | R1. Per-upload `disable_diarization` takes effect on the upload path | **done** | Stored at prepare (`api/endpoints/files/prepare_upload.py:110`), accepted at complete (`complete_upload.py:100,420`), replayed by `tasks/transcription/requested_options.py:37-86`, applied in `tasks/transcription/dispatch.py:407`; tests `backend/tests/api/test_per_file_options.py`, `tests/unit/transcription/test_requested_options.py` |
| 4 | R2. Profile owner, created, last-used | **done** | `SpeakerProfile.user_id`, `organization_id`, `created_at`, `last_interaction_at` (`models/speaker.py:46,47,89,67`; v450 backfill + `ix_speaker_profile_last_interaction_at`) |
| 5 | R2. Consent reference on each profile | **missing** | No column, no record |
| 6 | R2/Acceptance. Deleting a profile removes the profile, its averaged embedding and its per-file embeddings in DB and index; test asserts DB, index and object store are empty of it | **partial** | `DELETE /api/speaker-profiles/profiles/{uuid}` (`api/endpoints/speaker_profiles.py:439-520`) deletes the row, unlinks speakers, erases and verifies the profile embedding (`speaker_cleanup.reconcile_speaker_impact`). **Missing:** per-file voiceprints of the linked speakers stay in the speaker index; avatar delete failure is only logged (`:497-503`, `StorageError` swallowed) so the object store can keep a copy; no deletion report; no test asserting all three stores are empty |
| 7 | R2. Inactivity-based profile expiry (default off, documented recommended value) | **partial** | `privacy.voiceprint_retention_months` (`constants.py:757-759`, default 0) drives `privacy.voiceprint_retention_sweep` (`tasks/voiceprint_retention.py`, beat `celery_beat.py:233`): it purges **file** voiceprints whose linked profiles are stale and only **lists** stale profiles (`stale_profiles_left_empty`, `:188`). No profile expiry setting or action. No API or UI edits `privacy.voiceprint_retention_months` today (`rg voiceprint_retention_months backend/app/api` finds nothing) |
| 8 | R3. Account, user and organization erasure removes media, transcripts, embeddings, index docs, summaries, chat, objects; deletion report; backups window documented | **done** | `services/gdpr_erasure_service.py`, `services/erasure_receipt/` (receipt per store, `INVENTORY_VERSION`), v452; routes `api/endpoints/erasure_receipts.py:191,210`, `org_admin_erasure.py`, self-service `self_erasure.py` (`router.py:218`); doc `docs-site/docs/operations/gdpr-erasure.md` (backups: "until they rotate", resurrection re-erasure); tests `tests/integration/test_erasure_receipt_e2e.py`, `tests/api/test_chat_gdpr_erasure.py`, `tests/unit/erasure_receipt/test_erasure_inventory_coverage.py` |
| 9 | R4. Retention configurable per data type (files, profiles, chat, audit logs) | **partial** | Files `files.retention_*` (`services/system_settings_service.py:449-489`, `tasks/cleanup.py`), trash `files.trash_retention_days` (`constants.py:830`), chat `chat.retention_days` (`tasks/chat_retention.py`), voiceprints (row 7), legal acceptance `legal.acceptance_retention_days` (`tasks/legal_retention.py`), audit (row 10). **Missing:** profiles, consent records, request log, export archives; no single place shows or edits them |
| 10 | R4. Honor `AUDIT_LOG_RETENTION_DAYS` | **partial** | Read and enforced for the Postgres audit tables (`core/settings_security.py:147`, startup floor `core/config.py:360`, `tasks/audit_retention.py:49-60`, `audit_prune` SQL function v453). **Missing:** the OpenSearch audit indices `audit-logs-YYYY.MM` (`auth/audit.py:56`) are never pruned ("OpenSearch index retention is separate", `docs-site/docs/operations/audit-integrity.md`, Retention) |
| 11 | R4. Legal-hold behaviour intact | **done** | `content_hold` (v447/v467), `hold_guard`, `api/hold_refusal.refuse_if_frozen`, `tests/unit/holds/test_hold_freeze_coverage.py` (every write route and task classified); erasure defers on hold |
| 12 | R5. Whole-account export (media metadata, transcripts, summaries, speaker labels, profile metadata), JSON | **missing** | #796 open. Only per-file transcript export (`services/transcript_export_service.py`, v2 JSON `schemas/transcript_export_v2.TranscriptExportV2`) and a 100-file subtitle bulk export |
| 13 | R5. Profile export, JSON | **missing** | None |
| 14 | R6. Inferred gender: a switch, default per owner | **done** | `privacy.gender_inference_enabled` instance/org/user layers (`constants.py:671-677`, default ON per owner 2026-10-25, **kept ON by the 2026-12-09 ruling**). `DIAR_NATIVE_GENDER` no longer exists: the engine is asked per job (`transcription/config.py:42` `request_gender`, `engine_client/request_builder.py:234`), from the policy. The EU-strict preset turns it off (section 5.3) |
| 15 | R6. Disclosed when on | **partial** | Vendored privacy notice section 4 discloses it (`backend/app/legal/documents/privacy-notice.md:61,71`); in-app `components/privacy/SpeakerPrivacyNotice.svelte`. **Missing:** a clause in the operator templates (notice, consent texts) this plan adds |
| 16 | R6. Excluded from text sent to external AI providers | **done** | `tasks/speaker_identification_task.py:462-469` (`is_local_provider`, fails closed); internals doc "For operators" |
| 17 | R7. No package sends usage data without opt-in | **done** | `core/privacy_env.py`, compose `HF_HUB_DISABLE_TELEMETRY=1` on every service (`docker-compose.yml:379,464,...`), `Dockerfile.lite:171-176`, opt-in usage report `api/endpoints/admin_telemetry.py` (#1019), test `tests/unit/system/test_telemetry_disabled.py`. pyannote is gone from the v0.8.0 engine |
| 18 | R8. Data inventory page (every personal-data category, where, why, retention, third parties), kept in sync by a test | **partial** | Feature-limited table in `privacy-controls-internals.md` ("Data inventory", voiceprint and gender only). Machine-readable store registry `services/erasure_receipt/inventory.py` (`STORES` = `stores_pg.PG_STORES` + `stores_external.EXTERNAL_STORES`) with an FK-closure coverage test. No full page, no sync test |
| 19 | R9. Consent text, privacy notice template, retention schedule template | **partial** | The vendored `backend/app/legal/documents/privacy-notice.md` describes the software and says "The Software does not include a biometric consent-capture step or a published retention schedule" (`:89-91`); it is pinned by `MANIFEST.json` and must not be edited. The upload checkbox wording lives in `frontend/src/components/upload/UploadStepSpeakers.svelte` (a statement by the uploader). No operator templates |
| 20 | R9. Admin screen showing consent status | **missing** | None |
| 21 | R10. Access log: who viewed, exported or deleted a speaker profile | **missing** | No speaker-profile audit events (`auth/audit_events.py`). The pattern exists: `services/content_audit.py` (`GATED_EVENTS`, dedup, `audit.content_access.enabled`, default off) |
| 22 | Phase 1. Versioned legal acceptance | **done** | `legal_acceptance` (v441/v450/v451; `models/legal_acceptance.py`), `legal/registry.py` (hash of exact bytes), `legal/acceptance.py` |
| 23 | Phase 1. "No model training on customer voice data" written into the Terms | **missing (outside this repo)** | `terms-of-use.md` has no such clause (`rg -i train` finds nothing). It is vendored from `attevon-llc/legal`; this repo cannot edit it. The software trains on nothing; the new privacy-notice template states that (section 9) |
| 24 | Phase 2. Request-handling admin tooling | **partial** | Erasure only: `GET /api/admin/gdpr/erasures`, receipts, Scheduled erasures and Removed members panels (`OrgScheduledErasuresPanel.svelte`). No log or workflow for access, export, rectification, restriction, objection |
| 25 | Phase 2. Deletion report | **partial** | Erasure receipts are done (row 8). A profile delete has none (row 6) |
| 26 | Phase 3. Withdrawal with the same UX as granting; withdrawal deletes the voiceprints | **partial** | Per file: `PATCH /api/files/{uuid}/voiceprint-consent` `declined` queues the opt-out purge (`services/privacy/file_consent.py:99` `start_opt_out_purge`; UI `components/privacy/FileVoiceprintConsent.svelte`). **Missing** for profiles and for the person's own consent |
| 27 | Phase 3. Explicit Art. 9 consent wording and versioned notices | **missing** | |
| 28 | Phase 3. RoPA and DPIA templates | **missing** | |
| 29 | Phase 3. Data subject requests in-app (access/export, erasure, rectification, restriction, objection) with a request log | **partial** | Erasure: self-service request (#1354, off by default, `gdpr.self_erasure_enabled`), admin and org-admin erasure with the ledger. Everything else missing |
| 30 | Phase 3. Lawful basis and purpose on the consent record | **missing** | |
| 31 | Phase 3. EU-strict preset (and the US-biometric preset) | **missing** | |
| - | Phase 3. EU data region, EU representative, transfer mechanism, DPIA of the hosted service | **out of scope** | `opentranscribe-cloud` |

**Counts (rows 1-31): done 9, partial 12, missing 10.**

Reference checks the brief asked for (no separate requirement):

| Item | Finding |
|---|---|
| Erasure receipts | done, `services/erasure_receipt/` (row 8) |
| Legal hold | done (row 11) |
| Speaker profile delete | partial (row 6) |
| Account deletion | done (row 8); self-service off by default |
| `AUDIT_LOG_RETENTION_DAYS` | partial (row 10) |
| Gender default | current name `privacy.gender_inference_enabled`; `DIAR_NATIVE_GENDER` is gone (row 14) |
| `disable_diarization` | done (row 3) |
| Telemetry | done (row 17) |
| Data-flows annex | `backend/app/legal/documents/data-flows-annex.md`, vendored (pinned by `MANIFEST.json`, verified by `scripts/guards/verify_vendored.py`). **Never edit.** The data inventory page links to it for third-party flows |
| Org and tenant models | `models/organization.py`, `organization_policy` (v445), tenancy mode (`TENANCY_MODE`), capability `org.defaults` gates org-admin privacy routes (404 when off) |
| Audit log | `auth/audit.py` (OpenSearch `audit-logs-YYYY.MM`), outbox v459 (`services/audit_outbox.py`), org audit log `GET /api/org-admin/audit-logs` |
| Export endpoints | per-file only (row 12) |
| 404 concealment | `backend/app/api/CLAUDE.md:60-61`: a resource the caller cannot open is a 404, never a 403 (`tests/unit/files/test_file_route_conceal_guard.py`). Every new route in this plan follows it |

## 2. Scope

### 2.1 Build (this release)

| Area | Builds | Lane |
|---|---|---|
| Data model | consent record table, profile consent state and restriction, data subject request log, export job table; two migrations, a new schema-detect era | L1 |
| Settings layer | one registry of every privacy setting (existing keys + new), three presets, the bounds seam for the hosted repo, admin API | L1 |
| Consent | notice registry (versioned, hashed texts with operator overrides), consent recorded at upload and per profile with purpose, lawful basis, method and notice version; the profile layer in the gate (batch and live) | L3 |
| Lifecycle and deletion | profile-scoped voiceprint purge; profile delete that removes every copy and returns a report; consent withdrawal and restriction; profile inactivity expiry; one retention sweep for profiles, consent records, exports and the request log; OpenSearch audit index retention; access log on profile reads | L2 |
| Rights | account and profile JSON export (closes #796), the data subject request log with self-service and admin handling | L4 |
| Frontend | one admin screen "Privacy & data rights", self-service tab, upload consent prompt with the notice, profile consent/withdraw/restrict/export in the speaker UI, 12 locales | L5 |
| Docs | data inventory page with a sync test, consent wording templates (US biometric release, EU Art. 9), privacy notice template, retention schedule template, RoPA and DPIA templates, data-subject-request guide, updated privacy and erasure docs | L2 (existing ops/internals pages), L3 (features page), L5 (new compliance section) |

### 2.2 Out of scope

- Phase 3 items that exist only for a hosted EU offer: EU data region, EU representative, transfer
  mechanism (SCCs), hosted-service DPIA. `opentranscribe-cloud`.
- Platform enforcement (maximum retention per tier, per-region forcing). Seams only (5.4).
- Editing any vendored legal document under `backend/app/legal/documents/` (Terms training clause,
  row 23: owner action in `attevon-llc/legal`).
- Exporting raw voiceprint vectors (decision D7).
- Generic Art. 18 restriction of non-biometric processing (decision D8).

## 3. Design decisions

**D1. One gate, extended, not a second one.** Every voiceprint decision already goes through
`services/privacy/policy.py` (plan tier, entry gates, write backstop; layers platform > instance >
organization > user > file > consent hook). This plan adds one built-in layer, **profile**, inside
the same module: a profile whose consent is not `granted` while consent is required, or which is
restricted, is not a matching candidate and gets no averaged embedding. `locked_by` gains
`"profile"`. The extension seam in `consent.py` stays exactly as it is (no `CLOUD_SEAM_VERSION`
change for it); its docstring is updated to say the built-in record is the file and profile layers.
Rejected: a built-in consent *hook* (the hook request carries no profile for `create`, so it would
need a contract change, and hooks are meant for extensions).

**D2. The consent record is evidence; the state columns are the gate.** The fast, indexed state
stays on the row the gate reads: `media_file.voiceprint_consent` (existing) and
`speaker_profile.consent_state` (new). Every change of either writes one append-only
`voiceprint_consent_record` row in the same transaction (who recorded it, when, purpose, lawful
basis, method, notice key/version/sha256, locale, optional evidence reference). The profile row
points at its current record (`consent_record_id`, the "consent reference" of R2). Rejected: the
gate reading the latest record row (a correlated lookup on every candidate query; the state column
is what `_file_consent_allows` already proved fast).

**D3. Whose consent.** The person whose voice it is, as far as the software can know:
- per recording, the uploader **states** that participants agreed (existing checkbox, method
  `uploader_statement`; the wording must never claim consent was verified, pinned by
  `UploadStepSpeakers.voiceprintConsent.test.ts`);
- per profile (cross-recording identification of a named person), the profile owner or an admin
  records a consent: `subject_self` (the speaker is the signed-in user), `written_release_on_file`
  (BIPA-style signed release held by the operator, with an `evidence_reference` such as a document
  number), or `admin_recorded`.

**D4. Consent required is two switches.** `privacy.voiceprint_upload_consent_required` (existing,
per recording) and `privacy.profile_consent_required` (new, per profile). Both default **off**
(owner ruling: controls off by default). With the profile switch on, profiles without a `granted`
record are hidden from matching (not deleted), exactly like the file switch hides existing files.

**D5. Withdrawal deletes.** Withdrawing consent (profile) or declining (file, existing) queues a
purge through the existing two-pass, measured purge pipeline (`services/privacy/purge.py`), with a
new `profile` scope: the profile's embedding document, the voiceprint documents of every speaker
linked to it, voiceprint-made identities pointing at it (reverted as the existing `voiceprints`
target does), its speaker matches; the profile row, its name, avatar and human-made links stay
(names are not biometric). The record is kept as evidence. The UX is the same dialog shape as the
grant (one switch, one confirmation, the purge followed to completion with counts).

**D6. Profile delete removes every copy.** The delete route keeps its row-level work and
additionally runs the `profile` purge before removing the row, deletes the avatar with
verification (a failed object delete fails the request, 503, nothing half-deleted is reported as
done), and returns `202 {purge_task_id}`; the purge status (`GET /api/privacy/purge/{task_id}`,
existing) is the deletion report (counts per store, residual, verified). Deleting a file still
never deletes a named profile (`file_cleanup_service.py`, unchanged; acceptance test 1).

**D7. Exports carry metadata, not vectors.** A profile export lists the profile, its consent
records, its occurrences (file and speaker ids, labels), embedding count, model id and dates. The
raw embedding vector is not exported: it is a derived template, not data the person provided
(Art. 20), and handing it out enables misuse; Art. 15 is met by describing it. Documented in the
inventory page.

**D8. Restriction and objection map onto controls that exist.** Restriction (Art. 18) of
**biometric** processing: `speaker_profile.restricted_at` (kept, not matched, not updated) and, for
a whole account, the user's own voiceprint and gender switches set off without a purge. Objection
(Art. 21): file `declined`, user switch off, or profile withdrawal. Rectification (Art. 16): the
existing edit routes (speaker names, profile, transcript). Each request is logged and linked to the
action taken. Restricting non-biometric processing of a recording is handled by the operator and
recorded in the log; no new freeze mechanism (the legal hold already freezes deletion).

**D9. Presets write values, they are not modes.** Applying a preset writes each listed key once,
audited per key, after a preview of the diff. Afterwards every key is an ordinary setting; the
screen shows "EU-strict, changed since applied" when any key differs. Presets never switch on
automatic deletion of recordings or chats (files and chat retention are shown as recommendations,
not written): bulk deletion of primary content is an operator decision.

**D10. One API reads everything; each key keeps one editor.** `GET /api/admin/privacy-policy`
returns every privacy-relevant value. Keys this plan owns, and the existing `privacy.*` keys, are
edited there. Keys that already have an editor elsewhere (files and trash retention, chat
retention, self-service erasure, legal-acceptance retention, content-access audit, the
`AUDIT_LOG_RETENTION_DAYS` env value) are returned as a read-only `linked` block with the section
that edits them, and a preset writes them through their owning service's setter. No key gets a
second editor (CLAUDE.md: "never leave two paths doing the same job").

## 4. Data model

Integer keys inside, UUIDs outside. All DDL idempotent raw SQL (`backend/alembic/CLAUDE.md`).
Constraints added to existing tables `NOT VALID` then `VALIDATE` under `SET LOCAL lock_timeout =
'30s'` (the v463 shape). New tables are new, so their constraints are created inline.

### 4.1 `v498_add_voiceprint_consent_record`

`down_revision = "v497_seed_search_chunk_settings"`. If `fu/l566` has not merged when L1 starts,
chain after `v496_replace_unserved_local_models` and say so in the docstring; the coordinator
re-chains at merge (the documented re-chain practice in `backend/alembic/CLAUDE.md`). Add the
reservation row to that file's table: `#1132 privacy | fu/p1132-* | v498, v499`.

```sql
CREATE TABLE IF NOT EXISTS voiceprint_consent_record (
  id                  SERIAL PRIMARY KEY,
  uuid                UUID NOT NULL UNIQUE,
  organization_id     INTEGER REFERENCES organization(id) ON DELETE SET NULL,
  subject_kind        VARCHAR(16) NOT NULL,      -- 'file' | 'profile'
  media_file_id       INTEGER REFERENCES media_file(id) ON DELETE SET NULL,
  speaker_profile_id  INTEGER REFERENCES speaker_profile(id) ON DELETE SET NULL,
  subject_uuid        UUID NOT NULL,             -- the file's or profile's uuid, kept after deletion
  action              VARCHAR(16) NOT NULL,      -- 'grant' | 'decline' | 'withdraw'
  purpose             VARCHAR(40) NOT NULL,      -- 'voiceprint_create' | 'cross_recording_identification' | 'profile_sharing'
  lawful_basis        VARCHAR(32) NOT NULL,      -- 'consent' | 'explicit_consent' | 'contract' | 'legal_obligation' | 'legitimate_interests' | 'employment' | 'other'
  method              VARCHAR(32) NOT NULL,      -- 'uploader_statement' | 'subject_self' | 'written_release_on_file' | 'admin_recorded' | 'retention' | 'erasure'
  notice_key          VARCHAR(128),              -- NULL only for action 'withdraw' by retention/erasure
  notice_version      VARCHAR(32),
  notice_sha256       CHAR(64),
  locale              VARCHAR(35),
  evidence_reference  VARCHAR(200),              -- operator text, e.g. "signed release R-123"
  recorded_by_user_id INTEGER REFERENCES "user"(id) ON DELETE SET NULL,
  recorded_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  subject_erased_at   TIMESTAMPTZ,
  retain_until        TIMESTAMPTZ,
  CONSTRAINT ck_vcr_subject_kind CHECK (subject_kind IN ('file','profile')),
  CONSTRAINT ck_vcr_action CHECK (action IN ('grant','decline','withdraw')),
  CONSTRAINT ck_vcr_purpose CHECK (purpose IN ('voiceprint_create','cross_recording_identification','profile_sharing')),
  CONSTRAINT ck_vcr_lawful_basis CHECK (lawful_basis IN ('consent','explicit_consent','contract','legal_obligation','legitimate_interests','employment','other')),
  CONSTRAINT ck_vcr_method CHECK (method IN ('uploader_statement','subject_self','written_release_on_file','admin_recorded','retention','erasure')),
  CONSTRAINT ck_vcr_notice CHECK ((notice_key IS NULL) = (notice_version IS NULL) AND (notice_key IS NULL) = (notice_sha256 IS NULL)
                                   AND (action = 'withdraw' OR notice_key IS NOT NULL)),
  CONSTRAINT ck_vcr_sha CHECK (notice_sha256 IS NULL OR notice_sha256 ~ '^[0-9a-f]{64}$'),
  CONSTRAINT ck_vcr_evidence_len CHECK (evidence_reference IS NULL OR char_length(evidence_reference) <= 200)
);
CREATE INDEX IF NOT EXISTS ix_vcr_profile_recorded ON voiceprint_consent_record (speaker_profile_id, id DESC) WHERE speaker_profile_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_vcr_file_recorded    ON voiceprint_consent_record (media_file_id, id DESC)      WHERE media_file_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_vcr_org_id           ON voiceprint_consent_record (organization_id, id DESC);
CREATE INDEX IF NOT EXISTS ix_vcr_retain_until     ON voiceprint_consent_record (retain_until)             WHERE retain_until IS NOT NULL;

ALTER TABLE speaker_profile ADD COLUMN IF NOT EXISTS consent_state VARCHAR(16) NOT NULL DEFAULT 'unspecified';
ALTER TABLE speaker_profile ADD COLUMN IF NOT EXISTS consent_record_id INTEGER;
ALTER TABLE speaker_profile ADD COLUMN IF NOT EXISTS restricted_at TIMESTAMPTZ;
-- FK and CHECK: NOT VALID + VALIDATE (guarded DO blocks), CHECK created last:
--   fk_speaker_profile_consent_record  -> voiceprint_consent_record(id) ON DELETE SET NULL
--   ck_speaker_profile_consent_state    consent_state IN ('unspecified','granted','withdrawn')
```

`ADD COLUMN ... DEFAULT 'unspecified'` with a constant default is a catalog-only change on
PostgreSQL 11+ (no table rewrite; PostgreSQL docs, ALTER TABLE, Notes). Guard trigger
`trg_voiceprint_consent_record_guard` (function `voiceprint_consent_record_guard()`), modelled on
v451's `trg_legal_acceptance_guard`:

- INSERT: allowed.
- UPDATE: only (a) any of `media_file_id`, `speaker_profile_id`, `recorded_by_user_id`,
  `organization_id` going to NULL through an FK `SET NULL` (when the subject FK goes NULL the
  trigger sets `subject_erased_at = now()`, blanks `evidence_reference` and `locale`, and sets
  `retain_until = now() + privacy_consent_record_retention_days()` when that function returns a
  positive number, else leaves it NULL = keep); (b) `retain_until` set by the service. Everything
  else raises SQLSTATE 42501.
- DELETE: only when `current_setting('opentranscribe.consent_retention_sweep', true) = 'on'` and
  `retain_until < now()`. TRUNCATE refused.
- `privacy_consent_record_retention_days()` reads `system_settings` key
  `privacy.consent_record_retention_days` (0 = keep), never raises (a bad value reads as 0).

Register in `app/db/audit_protection.py` as
`ProtectedTable(name="voiceprint_consent_record", own_guard="trg_voiceprint_consent_record_guard",
app_delete=True, nullable_on_cascade=(...four FK columns...), mutable_columns=("retain_until",),
reason="consent evidence (#1132)")`. Downgrade: refuses while any row exists unless
`OT_ALLOW_CONSENT_DOWNGRADE=1` (the v454 precedent), then drops trigger, function, columns, table.

### 4.2 `v499_add_data_subject_request_and_export`

`down_revision = "v498_add_voiceprint_consent_record"`.

```sql
CREATE TABLE IF NOT EXISTS privacy_export (
  id                    SERIAL PRIMARY KEY,
  uuid                  UUID NOT NULL UNIQUE,
  user_id               INTEGER NOT NULL REFERENCES "user"(id) ON DELETE CASCADE,  -- whose data
  organization_id       INTEGER REFERENCES organization(id) ON DELETE SET NULL,     -- org_member scope
  scope                 VARCHAR(16) NOT NULL,     -- 'account' | 'profile' | 'org_member'
  speaker_profile_id    INTEGER REFERENCES speaker_profile(id) ON DELETE SET NULL,
  requested_by_user_id  INTEGER REFERENCES "user"(id) ON DELETE SET NULL,
  status                VARCHAR(16) NOT NULL DEFAULT 'pending', -- pending|running|ready|failed|expired
  object_key            VARCHAR(512),
  size_bytes            BIGINT,
  sha256                CHAR(64),
  counts                JSONB NOT NULL DEFAULT '{}'::jsonb,
  error_code            VARCHAR(64),
  created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
  started_at            TIMESTAMPTZ,
  finished_at           TIMESTAMPTZ,
  expires_at            TIMESTAMPTZ,
  CONSTRAINT ck_privacy_export_scope  CHECK (scope IN ('account','profile','org_member')),
  CONSTRAINT ck_privacy_export_status CHECK (status IN ('pending','running','ready','failed','expired')),
  CONSTRAINT ck_privacy_export_profile CHECK ((scope = 'profile') = (speaker_profile_id IS NOT NULL) OR status IN ('failed','expired')),
  CONSTRAINT ck_privacy_export_counts CHECK (jsonb_typeof(counts) = 'object'),
  CONSTRAINT ck_privacy_export_ready  CHECK (status <> 'ready' OR (object_key IS NOT NULL AND expires_at IS NOT NULL AND sha256 IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS ix_privacy_export_user_id ON privacy_export (user_id, id DESC);
CREATE INDEX IF NOT EXISTS ix_privacy_export_due     ON privacy_export (expires_at) WHERE status = 'ready';
CREATE INDEX IF NOT EXISTS ix_privacy_export_stale   ON privacy_export (created_at) WHERE status IN ('pending','running');
CREATE UNIQUE INDEX IF NOT EXISTS uq_privacy_export_active
  ON privacy_export (user_id, scope, COALESCE(speaker_profile_id, 0), COALESCE(organization_id, 0))
  WHERE status IN ('pending','running');

CREATE TABLE IF NOT EXISTS data_subject_request (
  id                    SERIAL PRIMARY KEY,
  uuid                  UUID NOT NULL UNIQUE,
  organization_id       INTEGER REFERENCES organization(id) ON DELETE SET NULL,
  kind                  VARCHAR(16) NOT NULL,   -- access|export|erasure|rectification|restriction|objection
  status                VARCHAR(16) NOT NULL DEFAULT 'received', -- received|in_progress|completed|rejected|cancelled
  channel               VARCHAR(16) NOT NULL,   -- self_service|admin_recorded
  subject_user_id       INTEGER REFERENCES "user"(id) ON DELETE SET NULL,
  subject_user_uuid     UUID,
  subject_reference     VARCHAR(200),           -- a non-user subject, operator text
  speaker_profile_id    INTEGER REFERENCES speaker_profile(id) ON DELETE SET NULL,
  requested_by_user_id  INTEGER REFERENCES "user"(id) ON DELETE SET NULL,
  handled_by_user_id    INTEGER REFERENCES "user"(id) ON DELETE SET NULL,
  message               TEXT,
  received_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
  due_at                TIMESTAMPTZ NOT NULL,
  extended_due_at       TIMESTAMPTZ,
  extension_reason      VARCHAR(500),
  completed_at          TIMESTAMPTZ,
  outcome               VARCHAR(32),            -- fulfilled|partially_fulfilled|refused_identity|refused_exemption|withdrawn_by_subject|no_data
  response_note         VARCHAR(2000),
  privacy_export_id     INTEGER REFERENCES privacy_export(id) ON DELETE SET NULL,
  erasure_ledger_id     INTEGER REFERENCES erasure_ledger(id) ON DELETE SET NULL,
  consent_record_id     INTEGER REFERENCES voiceprint_consent_record(id) ON DELETE SET NULL,
  retain_until          TIMESTAMPTZ,
  updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT ck_dsr_kind    CHECK (kind IN ('access','export','erasure','rectification','restriction','objection')),
  CONSTRAINT ck_dsr_status  CHECK (status IN ('received','in_progress','completed','rejected','cancelled')),
  CONSTRAINT ck_dsr_channel CHECK (channel IN ('self_service','admin_recorded')),
  CONSTRAINT ck_dsr_subject CHECK (subject_user_uuid IS NOT NULL OR subject_reference IS NOT NULL OR speaker_profile_id IS NOT NULL
                                    OR status IN ('completed','rejected','cancelled')),
  CONSTRAINT ck_dsr_message_len CHECK (message IS NULL OR char_length(message) <= 2000),
  CONSTRAINT ck_dsr_closed  CHECK ((status IN ('completed','rejected','cancelled')) = (completed_at IS NOT NULL)),
  CONSTRAINT ck_dsr_outcome CHECK (outcome IS NULL OR outcome IN ('fulfilled','partially_fulfilled','refused_identity','refused_exemption','withdrawn_by_subject','no_data')),
  CONSTRAINT ck_dsr_extension CHECK ((extended_due_at IS NULL) = (extension_reason IS NULL))
);
CREATE INDEX IF NOT EXISTS ix_dsr_org_status_id  ON data_subject_request (organization_id, status, id DESC);
CREATE INDEX IF NOT EXISTS ix_dsr_status_id      ON data_subject_request (status, id DESC);
CREATE INDEX IF NOT EXISTS ix_dsr_subject_id     ON data_subject_request (subject_user_id, id DESC) WHERE subject_user_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_dsr_open_due       ON data_subject_request (due_at) WHERE status IN ('received','in_progress');
CREATE INDEX IF NOT EXISTS ix_dsr_retain_until   ON data_subject_request (retain_until) WHERE retain_until IS NOT NULL;
```

A BEFORE UPDATE trigger `trg_data_subject_request_pseudonymise` blanks `message` and
`subject_reference` when `subject_user_id` goes NULL through the FK (account erased): the log
keeps that a request was handled (Art. 5(2) accountability) without the person's words. The detection
marker is `ck_dsr_extension`, the last object created (create the trigger before it).

Classification:
- `data_subject_request`: `audit_protection.EXEMPT_TABLES` ("a workflow table: status moves
  forward; every change is an audit event, `privacy.dsr.*`").
- `privacy_export`: `EXEMPT_TABLES` ("job state; the archive is personal data deleted with the
  account and by its expiry").
- Erasure inventory (`services/erasure_receipt/stores_pg.py`): `pg.privacy_export` deleted (user
  CASCADE); `pg.data_subject_request` `de_attributed` (FK SET NULL + trigger);
  `pg.voiceprint_consent_record` `de_attributed` with reason `consent_evidence`; bump
  `INVENTORY_VERSION` to 2 (meaning of a receipt changes: new stores). The FK-closure test
  (`tests/unit/erasure_receipt/test_erasure_inventory_coverage.py`) must pass with them.

### 4.3 Models

- `backend/app/models/voiceprint_consent_record.py` `VoiceprintConsentRecord` (constants for the
  value sets, `__table_args__` mirroring every CHECK and index so `test_orm_ddl_divergence.py`
  stays green).
- `backend/app/models/data_subject_request.py` `DataSubjectRequest`.
- `backend/app/models/privacy_export.py` `PrivacyExport`.
- `backend/app/models/speaker.py` `SpeakerProfile`: `consent_state`, `consent_record_id`,
  `restricted_at`, plus the CHECK in `__table_args__`.
- `backend/app/models/__init__.py` exports.

### 4.4 Schema detection (`backend/app/db/CLAUDE.md`, "Adding a schema change" step 4)

`data_safety.py` is already 350 lines on `fu/l566` (over the cap), so start a new era module, as
the CLAUDE.md rule says:

- `backend/app/db/schema_detect/privacy_rights.py`: `PrivacyRightsFacts` with
  `has_consent_record: bool` (`cat.has_constraint("ck_speaker_profile_consent_state")`, the last
  object v498 creates) and `has_dsr_and_export: bool` (`cat.has_constraint("ck_dsr_extension")`);
  `probe(cat, tables)`; `matches_v498(f) = data_safety.matches_v497(f) and
  f.privacy.has_consent_record`; `matches_v499(f) = matches_v498(f) and
  f.privacy.has_dsr_and_export`; `ARMS = ((matches_v499, "v499_..."), (matches_v498, "v498_..."))`.
  If v497 is not merged at L1 time, use `matches_v496` and fix at re-chain.
- `ladder.py`: `SchemaFacts.privacy: PrivacyRightsFacts`, `collect_facts` calls
  `privacy_rights.probe` **last** (oldest era first), `LADDER = privacy_rights.ARMS +
  data_safety.ARMS + ...`.
- `tests/unit/tooling/test_schema_detection_ladder.py`: add both steps to `_MODERN_CHAIN`; the fake
  catalog answers the two constraints. Check `test_schema_detection_traps.py` (L566 touched it)
  for an era list.
- `backend/app/db/CLAUDE.md`: list the new era module and both revisions in the version context.

## 5. The privacy-policy settings layer

### 5.1 One module: `backend/app/services/privacy/settings_registry.py`

A frozen tuple `PRIVACY_SETTINGS` of `PrivacySetting(key, kind, default, minimum, maximum,
choices, group, editor)`; `editor` is `"privacy"` (edited through `/admin/privacy-policy`) or a
`LinkedEditor(section_id, setter)` (D10). Functions: `read_privacy_settings(db) ->
PrivacySettings` (ONE `SELECT key, value FROM system_settings WHERE key = ANY(:keys)`, parse with
coded defaults, then apply bounds, 5.4), `validate_update(changes) -> dict` (422 on type, range or
choice errors), `write_privacy_settings(db, changes, actor_user_id) -> list[ChangeRecord]`
(through `system_settings_service.set_setting`; calls `clear_write_backstop_cache()` and
`request_label_resync` exactly as `policy_admin.update_instance_policy` does today for the two
switches). `policy_admin.read_instance_policy` / `update_instance_policy` become thin callers of
it, so there is one reader and one writer.

Constants (all in `core/constants.py`, block "Privacy policy layer"):

| Key | Kind | Default (self-hosted) | Bounds | Editor | Status |
|---|---|---|---|---|---|
| `privacy.voiceprint_matching_enabled` | bool | **true** | | privacy | existing |
| `privacy.gender_inference_enabled` | bool | **true** | | privacy | existing |
| `privacy.voiceprint_upload_consent_required` | bool | false | | privacy | existing |
| `privacy.profile_consent_required` | bool | false | | privacy | new |
| `privacy.profile_sharing_consent_required` | bool | false | | privacy | new: sharing another user's profile for matching needs a `profile_sharing` grant |
| `privacy.voiceprint_lawful_basis` | enum (record set) | `consent` | lawful_basis set | privacy | new: default basis written on records |
| `privacy.upload_notice_key` | enum (notice keys) | `voiceprint-upload-statement` | registry keys | privacy | new |
| `privacy.profile_notice_key` | enum | `voiceprint-upload-statement`* | registry keys | privacy | new (*the generic statement; presets pick the US or EU text) |
| `privacy.voiceprint_retention_months` | int | 0 (off) | 0-120 | privacy | existing key, first editor |
| `privacy.profile_inactivity_expiry_days` | int | 0 (off) | 0 or 30-3650 | privacy | new |
| `privacy.profile_expiry_action` | enum | `erase_voiceprints` | `erase_voiceprints`, `delete_profile` | privacy | new |
| `privacy.consent_record_retention_days` | int | 0 (keep) | 0 or 365-3650 | privacy | new (read by the v498 SQL function) |
| `privacy.dsr_response_days` | int | 30 | 7-90 | privacy | new |
| `privacy.dsr_log_retention_days` | int | 0 (keep) | 0 or 365-3650 | privacy | new |
| `privacy.export_self_service_enabled` | bool | **true** | | privacy | new |
| `privacy.export_retention_hours` | int | 168 | 1-720 | privacy | new |
| `privacy.access_log_enabled` | linked: `audit.content_access.enabled` | false | | linked (Audit section) | existing |
| `gdpr.self_erasure_enabled` (+ grace days, org delays, removed-member grace) | linked | false / 14 / 72 / 72 / 14 | existing | linked (`PUT /admin/self-erasure`) | existing |
| `files.retention_enabled` / `files.retention_days`, `files.trash_retention_days` | linked | false / 90, 30 | existing | linked (Data & Storage) | existing; presets do not write them (D9) |
| `chat.retention_days` | linked | 0 | existing | linked (Chat settings) | existing; presets do not write it (D9) |
| `legal.acceptance_retention_days` | linked | 2190 | >= 365 | linked (Legal settings) | existing |
| `AUDIT_LOG_RETENTION_DAYS` | env, read-only | 0 | 0 or >= 365 | env | existing (shown, never written) |

Self-hosted defaults are therefore exactly today's behaviour (every feature on, every new control
off or permissive). The export self-service switch defaults **on**: it adds a capability and
restricts nothing.

### 5.2 Presets: `backend/app/services/privacy/presets.py`

`PRESETS: dict[str, Mapping[str, object]]` and `preview(db, name) -> PresetDiff` /
`apply(db, name, actor) -> PresetResult`. Stored record: `system_settings`
`privacy.preset_applied` = JSON `{"name", "applied_at", "values_sha256"}`; "changed since applied"
is computed by comparing the current values' hash.

| Key | `self_hosted_default` | `us_biometric` (BIPA, CUBI, WA, CCPA/CPRA) | `eu_strict` (GDPR Art. 9) |
|---|---|---|---|
| voiceprint matching | on | on | on |
| gender inference | on | on (disclosed in the notice) | **off** |
| upload consent required | off | **on** | **on** |
| profile consent required | off | **on** | **on** |
| profile sharing consent required | off | **on** | **on** |
| lawful basis written on records | `consent` | `consent` | `explicit_consent` |
| upload notice | `voiceprint-upload-statement` | `us-biometric-release` | `eu-art9-explicit-consent` |
| profile notice | `voiceprint-upload-statement` | `us-biometric-release` | `eu-art9-explicit-consent` |
| voiceprint retention (months) | 0 | 12 | 12 |
| profile inactivity expiry (days) | 0 | 365 (CUBI: one year after the purpose ends; BIPA: at most 3 years after last interaction) | 365 |
| profile expiry action | `erase_voiceprints` | `erase_voiceprints` | `delete_profile` |
| consent record retention (days after the subject is gone) | 0 | 1095 | 1095 |
| DSR response days | 30 | 45 (CCPA) | 30 (Art. 12(3)) |
| DSR log retention (days after close) | 0 | 1095 | 1095 |
| export self-service | on | on | on |
| export archive lifetime (hours) | 168 | 168 | 72 |
| linked: content-access audit (access log) | off | **on** | **on** |
| linked: self-service erasure | off | **on** (CCPA deletion right) | **on** |
| linked: files / chat retention | not written | recommendation shown | recommendation shown |

The legal citations in the preset rows go in the code comment above each preset and in the
docs page, each marked "counsel to confirm". A linked key whose capability is off on the
deployment (e.g. `audit.content_access`) is reported in `skipped` with the reason, never
silently dropped.

### 5.3 Admin API (L1)

All under `/api/admin/privacy-policy`, `get_current_active_superuser`, existing router
(`api/endpoints/privacy.py` `admin_router`).

| Method, path | Request | Response | Audit |
|---|---|---|---|
| `GET ""` (extended) | | `InstancePrivacyPolicy`: the three existing booleans kept as they are (frontend compatibility) + `settings: PrivacySettingsOut` (every `privacy` key, typed fields), `linked: LinkedPrivacySettingsOut` (values + `section_id`), `preset: PresetStateOut \| null` (`name`, `applied_at`, `changed_since_applied`), `bounds: list[SettingBoundOut]` (empty in core) | none |
| `PUT ""` (extended) | `InstancePrivacyPolicyUpdate`: existing three fields + `settings: PrivacySettingsUpdate` (all optional, partial; at least one field) | as GET | `admin.settings.change` per changed key (key, old, new; never text values of notices) |
| `GET /presets` | | `list[PresetOut]` (`name`, `values`, `diff: list[{key, current, preset}]`, `skipped: list[{key, reason}]`) | none |
| `POST /presets/{name}/apply` | `{"confirm": true, "expected_diff_sha256": str}` (409 `preset_diff_changed` when the diff moved since preview; 404 unknown name) | `PresetApplyResult` (`changes`, `skipped`, policy) | `privacy.preset.apply` (name, keys changed) + `admin.settings.change` per key |

### 5.4 Seams for the hosted repo (`backend/app/services/privacy/settings_bounds.py`)

`PrivacySettingsBounds` (per key: `minimum`, `maximum`, `forced`, `reason`), resolver type
`Callable[[Session, int | None], PrivacySettingsBounds | None]`,
`set_privacy_settings_bounds_resolver()` / `reset_...()`, community resolver returns `None`.
`read_privacy_settings` clamps to bounds; `validate_update` and preset apply refuse a value outside
them with 409 `{"code": "bound_by_platform", "key": ..., "reason": ...}`; GET reports them. A
resolver that raises is treated as "most restrictive known value" for booleans that restrict
(consent required = true) and as no change for others, logged (fail closed for restricting
switches only). The org layer for the new keys is not built now; the registry carries
`org_overridable: bool` (false for all new keys) so the hosted repo can add org columns later
without changing the registry's shape. Bump `CLOUD_SEAM_VERSION` 14 -> 15
(`backend/app/auth/constants.py:208` with a changelog comment line) and add a section to
`docs/design/v080_downstream_changes.md` (new tables, new seam, new audit events, the profile
layer and `locked_by: "profile"`, the delete route's 204 -> 202 change).

## 6. API endpoints (all lanes)

Thin handlers over services; no ORM in handlers (`orm_call_in_api` guard); UUIDs in paths;
inaccessible = 404; refused under a support-access grant where the route writes for a person (the
existing `privacy.py` pattern). Every list is cursor-paged (`cursor` = opaque base64 of the last
`id`, `limit` 1-100, default 50; `next_cursor` in the response), never `OFFSET`.

| Lane | Method, path | Who | Request -> response | Audit event |
|---|---|---|---|---|
| L3 | `GET /api/privacy/notices` | any user | -> `list[NoticeOut]` (`key`, `version`, `sha256`, `title`, `purpose`, `markdown`, `source`: `built_in`/`operator`, `locale`) for the effective notices | none |
| L3 | `PUT /api/admin/privacy-notices/{key}` | super_admin | `{version: str<=32, markdown: str<=20000}` -> `NoticeOut`; 409 `version_exists` when that version was already recorded against a different text | `privacy.notice.change` (key, version, sha) |
| L3 | `DELETE /api/admin/privacy-notices/{key}` | super_admin | -> 204 (back to the built-in text) | `privacy.notice.change` |
| L3 | `POST /api/files/prepare`, `/files/complete` (extended) | uploader | + `voiceprint_consent_notice: {key, version, sha256}` (required when `voiceprint_consent = granted` and upload consent is required; 409 `consent_notice_outdated` when not the effective notice) | `privacy.file_consent.change` (existing) |
| L3 | `PATCH /api/files/{uuid}/voiceprint-consent` (extended) | owner | + optional `notice` as above for `granted` -> existing body + `consent_record_uuid` | existing |
| L3 | `GET /api/privacy/consent/profiles/{profile_uuid}` | profile owner, org admin of its org, super_admin | -> `ProfileConsentOut` (`state`, `restricted`, `current_record`, `records` page) | `content.speaker_profile.view` (gated, L2's helper) |
| L3 | `POST /api/privacy/consent/profiles/{profile_uuid}/grant` | same | `{purpose, method, notice: {key, version, sha256}, lawful_basis?, evidence_reference?<=200}` -> 201 `ConsentRecordOut`; 409 `consent_notice_outdated`; 409 `profile_restricted` | `privacy.consent.grant` |
| L3 | `GET /api/privacy/consent/me` | any user | -> `MyConsentSummaryOut` (counts by state of own profiles and own files, page of own profiles with state) | none |
| L3 | `GET /api/admin/privacy/consent` and `GET /api/org-admin/privacy/consent` (cap `org.defaults`) | super_admin / org admin | `?state=&cursor=&limit=` -> page of `ProfileConsentRow` (profile uuid, name, owner uuid, state, restricted, record purpose/version/recorded_at, notice outdated flag) | none |
| L2 | `POST /api/privacy/profiles/{profile_uuid}/withdraw-consent` | profile owner, org admin, super_admin | `{"confirm": "WITHDRAW"}` -> 202 `{consent_record_uuid, purge_task_id}`; 503 if the purge could not be queued (state is still saved, a repeat retries) | `privacy.consent.withdraw` + purge events |
| L2 | `PUT /api/privacy/profiles/{profile_uuid}/restriction` | same | `{"restricted": bool}` -> `{restricted, restricted_at}` | `privacy.profile.restrict` |
| L2 | `DELETE /api/speaker-profiles/profiles/{profile_uuid}` (changed) | existing | -> **202** `{purge_task_id}`; report at `GET /api/privacy/purge/{task_id}` (existing) | `speaker_profile.delete` (always) + purge events |
| L2 | existing profile reads (occurrences, avatar, detail routes in `speaker_profiles*.py`) | existing | unchanged | `content.speaker_profile.view` via `content_audit.record_content_event` (gated by `audit.content_access.enabled`, deduplicated) |
| L4 | `POST /api/privacy/me/exports` | any user (409 `export_disabled` when `privacy.export_self_service_enabled` is off) | `{scope: "account" \| "profile", profile_uuid?}` -> 202 `ExportOut`; an active export of the same scope is returned instead of a new one | `privacy.export.requested` |
| L4 | `GET /api/privacy/me/exports` / `GET /api/privacy/me/exports/{uuid}` | owner | page / `ExportOut` (`status`, `counts`, `size_bytes`, `expires_at`, `error_code`) | none |
| L4 | `POST /api/privacy/me/exports/{uuid}/download` | owner | -> `{url, expires_at}` (presigned GET, 10 min, `Content-Disposition: attachment`) | `privacy.export.downloaded` |
| L4 | `POST /api/admin/privacy/exports` | super_admin | `{user_uuid, scope, profile_uuid?, dsr_uuid?}` -> 202 `ExportOut` | `privacy.export.requested` (`target_user_id`) |
| L4 | `POST /api/org-admin/privacy/exports` (cap `org.defaults`, refused under support grant) | org admin | `{user_uuid, dsr_uuid?}` -> 202 (scope `org_member`: only rows stamped with the org) | same |
| L4 | `POST /api/privacy/me/requests` | any user | `{kind, message?<=2000, profile_uuid?}` -> 201 `DsrOut`. `export`/`access` also queue the export when self-service export is on; `erasure` delegates to the existing self-erasure request when enabled and links the ledger entry, else stays `received` for an admin | `privacy.dsr.received` |
| L4 | `GET /api/privacy/me/requests`, `POST /api/privacy/me/requests/{uuid}/cancel` | owner | page / `DsrOut` | `privacy.dsr.status_change` |
| L4 | `GET /api/admin/privacy/requests`, `POST /api/admin/privacy/requests`, `PATCH /api/admin/privacy/requests/{uuid}` | super_admin | list `?status=&kind=&overdue=&cursor=`; create (recorded outside the app: `subject_user_uuid` or `subject_reference`, `received_at`, `kind`, `message`); patch (`status`, `outcome`, `response_note`, `extended_due_at` + `extension_reason`, links `export_uuid` / `erasure_ledger_uuid` / `consent_record_uuid`) | `privacy.dsr.received`, `privacy.dsr.status_change` (ids and codes only) |
| L4 | same three under `/api/org-admin/privacy/requests` | org admin (cap `org.defaults`) | scoped to the caller's org | same, stamped with the org |
| L1 | `/api/admin/privacy-policy` GET/PUT/presets | super_admin | section 5.3 | section 5.3 |

New `AuditEventType` members (all added by L1 in `backend/app/auth/audit_events.py`, ids and
codes only, never names or free text): `privacy.consent.grant`, `privacy.consent.withdraw`,
`privacy.profile.restrict`, `privacy.notice.change`, `privacy.preset.apply`,
`privacy.export.requested`, `privacy.export.completed`, `privacy.export.downloaded`,
`privacy.dsr.received`, `privacy.dsr.status_change`, `speaker_profile.delete`,
`content.speaker_profile.view` (added to `content_audit.GATED_EVENTS` by L2). Org-stamped when the
record has an organization (they appear in the org audit log).

## 7. Services and tasks

### 7.1 Repository layer (L1)

SQL lives only here (`services/*_queries.py`, the repo's repository layer); helpers never commit.

- `services/privacy/consent_record_queries.py`: `insert_record(db, **fields) -> VoiceprintConsentRecord`;
  `set_profile_consent(db, profile_id, state, record_id)`; `set_profile_restricted(db, profile_id,
  restricted)`; `latest_for_profile(db, profile_id)`; `records_for_profile_page(db, profile_id,
  after_id, limit)` (`ix_vcr_profile_recorded`); `records_for_file_page(...)`;
  `profiles_by_state_page(db, *, organization_id | None, state | None, after_id, limit)`;
  `consent_counts_for_owner(db, user_id, organization_id)` (one grouped query);
  `expired_records_batch(db, now, limit)` (ids, `ix_vcr_retain_until`);
  `delete_expired_records(db, ids)` (sets `opentranscribe.consent_retention_sweep = 'on'` with
  `SET LOCAL` in the caller's transaction).
- `services/privacy/dsr_queries.py`: insert, get by uuid within scope, page by (org, status, kind),
  page for subject, overdue page, close/transition (one UPDATE with expected-status predicate,
  returns the row or None for a race), `expired_closed_batch`, `delete_batch`.
- `services/privacy/export_queries.py`: insert-or-get-active (INSERT ... ON CONFLICT on
  `uq_privacy_export_active` DO NOTHING, then SELECT), get for owner, page for owner,
  `mark_running/ready/failed`, `due_expiry_batch(now, limit)`, `stale_running_batch(cutoff, limit)`.
- `services/privacy/profile_privacy_queries.py`: `stale_profiles_batch(db, cutoff, after_id,
  limit)` (`ix_speaker_profile_last_interaction_at`, excluding profiles linked to a held file's
  speaker by `NOT EXISTS`), `profile_ids_linked_speakers(db, profile_id)`.

Every function above gets a query-plan test with `tests/query_plan.plan_of` (no `Seq Scan` on the
large tables), in `backend/tests/unit/privacy/test_privacy_rights_query_plans.py` (needs Postgres: DB
wave).

### 7.2 Consent gate placement (L3)

**Batch** (all already funnel through `policy.py`):

1. `policy._file_consent_allows` (file layer): unchanged logic.
2. New profile layer in `policy.py`:
   - `profile_consent_clause(required: bool)` -> SQLAlchemy boolean clause over `SpeakerProfile`
     (`restricted_at IS NULL AND (NOT :required OR consent_state = 'granted')`), defined once in
     `services/privacy/profile_consent_gate.py` and used by both candidate queries below, so batch
     and live cannot disagree.
   - `profile_consent_required(db)` reads the setting fresh (isolated, fail closed: an unreadable
     setting reads as required).
   - `filter_consented_profiles(db, profile_ids) -> list[int]` for Python-side lists.
   - `assert_profile_embedding_allowed(db, profile_id) -> bool` for the profile backstop.
3. Candidate selection: `PermissionService.get_matchable_profile_ids`
   (`services/permission_service.py:426`) applies the clause in its SQL (batch matcher, retroactive
   matching, suggestions). `filter_shareable_profiles` (`policy.py:510`) additionally requires a
   `profile_sharing` grant on the shared profile when `privacy.profile_sharing_consent_required` is
   on.
4. Profile embedding writes: `opensearch_service/profiles.py` `store_profile_embedding_v4` /
   `store_profile_embedding` (today gated by `assert_voiceprint_write_allowed(user, org)` at `:60`,
   `:297`) also call `assert_profile_embedding_allowed` with the profile id; the entry gate in
   `services/profile_embedding_service.update_profile_embedding` skips with `skipped_by_policy`.
5. Per-file speaker voiceprints remain governed by the file layer only (they are per recording);
   cross-file clustering already requires the file layer, and both presets turn on upload consent.

**Live**: the session's `vp` claim already comes from `voiceprint_decision_for_file` (file layer
included); the profile scope SQL in `services/live/profile_scope_queries.py`
(`profiles_with_voiceprint`) gains the same clause. On every grant, withdrawal and restriction
change, publish `voiceprint_events` `scope_changed` for the profile's owner and org (the existing
publisher), so open live sessions refresh their scope (`backend/app/services/live/CLAUDE.md`).

**Recording consent (L3, `services/privacy/consent_service.py`)**: `record_file_consent(db, file,
state, notice, actor, via)` called from `file_consent.stamp_new_file`, `restrict_at_complete` and
`change_state` (one record per state change, in the caller's transaction);
`grant_profile_consent(db, profile, purpose, method, notice, lawful_basis, evidence_reference,
actor)`; notice validation (`notices.require_current(key, version, sha256)`).

**Notices (L3, `services/privacy/notices.py`)**: built-in texts in
`backend/app/privacy_templates/` (front matter `key`, `version`, `title`, `purpose`, `status:
template`, and the header "Template, not legal advice; counsel to review"):
`voiceprint-upload-statement.md` (today's checkbox statement, v1, worded as a statement by the
uploader), `us-biometric-release.md` (written release: purpose, retention schedule and destruction
rule, length of term, no sale/disclosure, withdrawal), `eu-art9-explicit-consent.md` (explicit
consent to processing biometric data for unique identification, purposes, retention, right to
withdraw at any time without detriment, controller contact placeholders, gender-inference clause
when on). Operator override per key in `system_settings` `privacy.notice.<key>` (JSON `{version,
markdown}`); the effective notice is the override else the built-in; sha256 over the exact UTF-8
bytes served (the `legal/registry.py` rule). English only by design (legal text needs counsel per
language; the UI chrome around it is translated); stated in the docs and the screen.

### 7.3 Lifecycle, deletion and retention (L2)

- **Profile purge scope**: `services/privacy/purge.py` `ScopeKind` gains `"profile"`
  (`PurgeScope(kind="profile", profile_ids=(...), reason="withdrawal" | "delete" | "retention")`,
  validation like `files`); selection in `purge_voiceprints.py` (speaker docs of linked speakers,
  the profile doc, matches, voiceprint-made identities on the profile, promoted cluster centroids
  rebuilt); residual measures in `purge_residual.py` (profile doc 0, linked speakers' docs 0,
  machine identities on the profile 0). Two passes and `privacy_purge_pending` reuse as today.
- **`services/privacy/profile_lifecycle.py`**: `withdraw(db, profile, actor)` (record `withdraw`
  through L1 queries, `consent_state='withdrawn'`, queue the purge, publish scope change);
  `set_restricted(...)`; `delete_profile(db, profile, actor) -> task_id` (the current route body
  moves here; the avatar is removed with `minio_service.remove_object_reported` and a failure raises
  `StorageError` -> 503 before the row is deleted; then the purge with `reason="delete"`).
- **Retention, one beat task** `tasks/privacy_retention.py` `privacy.retention_sweep` (utility
  queue, daily 05:35, `BeatEffect.MUTATING`, `soft_time_limit=900`, `time_limit=960`), steps in
  `services/privacy/retention_steps.py`, each bounded to 200 rows per run and keyed by id
  cursor:
  1. profile expiry (`privacy.profile_inactivity_expiry_days > 0`): stale profiles not linked to a
     held file -> `erase_voiceprints` (profile purge, `reason="retention"`) or `delete_profile`;
     consent records written with `method='retention'`;
  2. consent records past `retain_until` -> delete (guard flag);
  3. exports: `ready` past `expires_at` -> remove the object (`remove_object_reported`, verified)
     then `expired`; `pending`/`running` older than 6 h -> `failed` (`error_code="stale"`);
  4. request log: closed rows older than `privacy.dsr_log_retention_days` -> delete.
  Returns counts per step; a step that fails logs and reports `error`, the others still run.
  The existing `privacy.voiceprint_retention_sweep` is unchanged (its key now has an editor).
- **Audit index retention**: `tasks/audit_retention.py` also deletes OpenSearch indices
  `audit-logs-YYYY.MM` whose month ended more than `AUDIT_LOG_RETENTION_DAYS` ago (floor
  enforced again in code), via the delete-index API, one index per call, names parsed strictly
  (`^audit-logs-\d{4}\.\d{2}$`), never a wildcard delete. Doc: `audit-integrity.md` Retention.
- **Erasure of exports**: `services/erasure_receipt/stores_external.py` gains
  `ExternalStore("s3.media.exports", "s3", "deleted", None, _s3_exports)` counting
  `exports/<user_uuid>/`; `destroy_extras.py` deletes that prefix (all versions, as the other
  media prefixes) for user and org_member scopes.
- **Access log**: `content.speaker_profile.view` recorded through
  `content_audit.record_content_event` on every per-profile read route (list routes record one
  event with a count, no ids beyond 100); `speaker_profile.delete` always recorded.

### 7.4 Export (L4)

Package `services/privacy/export/`:
- `archive_schema.py`: Pydantic v2 models, `EXPORT_SCHEMA = "opentranscribe.account_export"`,
  `EXPORT_SCHEMA_VERSION = 1`; `Manifest` (schema, version, generated_at, scope, subject uuid,
  counts, `exclusions: list[{kind, uuid, reason}]` for quarantined files, `redaction_applied`), `AccountOut`
  (non-secret profile fields and settings; never password hashes, tokens, MFA secrets, API keys),
  `FileEntry` (media metadata, tags, collections, comments, consent state and records) whose
  transcript is the existing `schemas/transcript_export_v2.TranscriptExportV2` document (speaker
  labels and display names, summary), `ProfileEntry` (D7), `ChatConversationEntry`,
  `ConsentRecordEntry`, `DsrEntry`.
- `collect.py`: iterators that page by id through the repositories (files by owner and scope,
  200 per page; segments through the existing transcript reads used by `build_json`), so memory is
  bounded per page.
- `writer.py`: `zipfile.ZipFile(tmp, "w", ZIP_DEFLATED, allowZip64=True)`, one JSON member per
  entry written with `ZipFile.open(name, "w", force_zip64=True)`; the temp file lives in the
  worker's scratch dir; size cap `PRIVACY_EXPORT_MAX_BYTES` (constants, 10 GiB) -> `failed`
  `too_large`, never a truncated archive (#796 criterion). Upload with the MinIO SDK
  `fput_object` (multipart) to `exports/<user_uuid>/<export_uuid>.zip`; sha256 computed while
  writing.
- `service.py`: request (dedupe via the unique index), status, presign
  (`minio_service.get_presigned_download_url`), redaction: the handler calls
  `resolve_effective_config` (the export-plane rule, `tests/unit/startup/test_export_plane_resolves_a_policy.py`)
  and the builder masks exactly as `transcript_export_service` does for `export_locked` /
  forced-redacted files; quarantined (takedown) files are excluded and listed; held files are
  included (a hold freezes changes, not reading).
- Task `tasks/privacy_export_task.py` `privacy.export_build` (utility queue, `acks_late=True`,
  `soft_time_limit=1800`, `time_limit=1860`, `max_retries=2`, retry backoff; idempotent: a rerun
  overwrites the same key), writes `privacy.export.completed`.

### 7.5 Data subject requests (L4)

`services/privacy/dsr_service.py`: create (due = received + `privacy.dsr_response_days`),
transitions (`received -> in_progress -> completed|rejected`, `received|in_progress ->
cancelled` by the subject), extension (once, reason required, at most +60 days for EU, +45 for
CCPA: bounded by a constant `DSR_MAX_EXTENSION_DAYS = 60`), linking (export, ledger, consent
record must belong to the same subject or a 409 `link_mismatch`), close sets `retain_until` from
`privacy.dsr_log_retention_days`. Self-service shortcuts as in section 6. Overdue rows are
shown with a flag (no notification job in this release; the admin list sorts overdue first).

## 8. Frontend (L5)

Read first: `frontend/CLAUDE.md`, `frontend/src/components/settings/CLAUDE.md`,
`frontend/src/components/settings/notes/settings-standard.md`,
`frontend/src/components/privacy/CLAUDE.md`, `frontend/src/lib/api/CLAUDE.md`.

- **One screen**: new settings section `privacy-data` ("Privacy & data rights"), in the **System**
  group, tabbed (`<Tabs sticky>`), tabs decided by a pure helper `$lib/settings/privacyDataTabs.ts`
  (+ test) as `privacyRedactionTabs.ts` does: `pd-mine` (everyone), `pd-policy`, `pd-consent`,
  `pd-retention`, `pd-requests` (admin; super_admin to edit, admin sees locked), loaded through
  `$lib/settings/sectionLoaders` (never a static import), `SECTION_MIN_ROLE` entry,
  `SECTION_ALIASES` for `privacy-policy`, `privacy-requests`.
  - `pd-policy`: preset picker (three cards, preview diff dialog, apply with confirm), then the
    switches and numbers of the registry (`PrivacySwitchCard` for booleans, number fields with the
    bounds), notice selection and the operator-override editor (markdown textarea, version field,
    preview, sha shown). `InstancePrivacyCard` **moves** here from `PrivacyRedactionSettings`
    (delete it there; `privacyRedactionTabs` keeps only redaction).
  - `pd-consent`: consent status table (cursor-paged, filter by state), "notice outdated" badge,
    record history drawer.
  - `pd-retention`: one table per data type: value, what happens, editor (inline for `privacy`
    keys, link for `linked` keys that opens the owning section), and the env-only audit value.
  - `pd-requests`: DSR list (overdue first), record-a-request dialog, detail with transitions,
    links, extension.
  - `pd-mine`: my consent summary, export (request, status, download), my requests (create,
    cancel), and `UserPrivacyCard` (**moves** here from `SpeakerIdentificationSection`) and
    `AccountErasureCard` (**moves** here from `UserProfileSettings`).
- **Upload**: `components/upload/UploadStepSpeakers.svelte` shows the effective upload notice
  (title + expandable text + version) when upload consent is required, sends
  `voiceprint_consent_notice`, handles 409 `consent_notice_outdated` by refetching.
- **Speaker profiles** (`routes/speakers/+page.svelte`, `components/speakers/`): consent badge
  and a "Voice identification consent" panel per profile using the same controlled-switch pattern
  as `FileVoiceprintConsent.svelte` (grant dialog with method, notice, evidence reference;
  withdraw with `PurgeConfirmDialog`-style confirm typing `WITHDRAW`, then follows the purge), a
  restrict toggle, "Export profile" (queues a profile export), delete now follows the 202 purge
  and shows the report counts.
- API modules: `$lib/api/privacy.ts` (extend), new `$lib/api/privacyRights.ts`; types only from
  `generated/openapi.d.ts`. Error codes mapped through `API_ERROR_CODE_KEYS` with literal-key maps.
- `stores/privacyPolicy` cache invalidated after any policy save or preset apply.
- i18n: every string in all 12 locales (`ar de en es fr it ja ko nl pt ru zh`; `ar` RTL), new
  audit event labels in `$lib/i18n/auditEventKeys.ts`; `npm run check:i18n` parity. Light and dark
  parity. Screenshot both themes of the new section (the e2e screenshot pattern
  `backend/tests/e2e/test_privacy_settings.py` uses) in the wave.

## 9. Docs and templates

| File | Lane | Content |
|---|---|---|
| `docs-site/docs/compliance/data-inventory.md` | L5 | Every personal-data category: what, store (named by erasure store key, e.g. `pg.speaker_profile`, `os.speakers`, `s3.media.exports`), why (purpose), lawful basis (operator to fill), retention control (registry key or "life of account"), deleted by (which erasure/purge), third parties (link to the vendored data-flows annex for egress; optional cloud ASR/LLM providers) |
| `backend/tests/unit/privacy/test_data_inventory_docs.py` | L5 | Parses the page's table; fails when a store key in `erasure_receipt.inventory.STORES` or a retention key in `settings_registry.PRIVACY_SETTINGS` is missing from the page, or the page names a key that does not exist |
| `docs-site/docs/compliance/data-subject-requests.md` | L5 | How each request kind is handled in-app, deadlines, extension, linking, what is logged |
| `docs-site/docs/compliance/presets.md` | L5 | The three presets, every value, why, citations marked "counsel to confirm" |
| `docs-site/docs/compliance/templates/privacy-notice-template.md` | L5 | Operator privacy notice template incl. voiceprints, gender inference disclosure when on, no model training on customer voice data, retention schedule reference, rights and contact placeholders |
| `.../templates/retention-schedule-template.md` | L5 | One row per data type with the registry key and the preset values |
| `.../templates/records-of-processing-template.md` | L5 | Art. 30 RoPA template pre-filled with the software's processing activities |
| `.../templates/dpia-template.md` | L5 | Art. 35 DPIA template for biometric identification (systematic description, necessity, risks, measures mapped to the controls) |
| `.../templates/consent-wording.md` | L5 | Shows the three app-served consent texts (included from `backend/app/privacy_templates/`, versions listed; a unit test asserts the listed versions equal the files' front matter) |
| `docs-site/sidebars.ts` | L5 | A "Compliance" category with the pages above |
| `docs-site/docs/features/privacy-controls.md` | L3 | Consent required (both switches), notices, granting per profile |
| `docs-site/docs/developer-guide/privacy-controls-internals.md` | L2 | Layer list gains `profile`; consent record; purge `profile` scope; retention sweep; access log; API reference for L2 routes; the "Consent" paragraph rewritten (core now ships a record) |
| `docs-site/docs/operations/gdpr-erasure.md`, `operations/audit-integrity.md` | L2 | New stores, consent evidence kept pseudonymised, export archives, audit index retention |

Every template starts with: "Template, not legal advice; counsel to review." No vendored file under
`backend/app/legal/documents/` is touched (`scripts/guards/verify_vendored.py` must stay green).

## 10. Tests

Unit = no Postgres/OpenSearch/MinIO (lanes run these). DB/integration = coordinator's wave
(`pending wave run` in the lane report). Red-then-green: each lane shows its new unit tests failing
before the change (in a `git archive HEAD` copy under `.claude/tmp/ot-redcheck.*` or by writing the
test first) and reports the failing output once.

### 10.1 Acceptance criteria -> tests

| Acceptance criterion | Test (file) | Kind | Red before |
|---|---|---|---|
| Deleting a file leaves its named speaker profiles | `tests/integration/test_profile_survives_file_delete.py`: seed file + profile linked to a speaker, delete the file, assert profile row and profile doc present | DB/integration | green today (guard test; record it as a regression guard, not a red-green) |
| Deleting a profile removes every copy: DB, index, object store | `tests/integration/test_profile_delete_every_copy.py`: profile with avatar, two linked speakers in two files; DELETE; wait for the purge task; assert no `speaker_profile` row, no profile doc, no voiceprint docs of the linked speakers (`os.speakers` count by ids = 0), no avatar object (`object_exists_and_size` None), purge status `completed`, `residual_ok` | DB/integration (OpenSearch + MinIO) | red: linked speakers' docs remain today |
| Avatar delete failure does not report success | `tests/api/test_profile_delete_storage_failure.py` (StorageError injected -> 503, row kept) | DB | red: 204 today |
| With consent absent or withdrawn, no embedding is written | unit `tests/unit/privacy/test_profile_consent_gate.py` (clause truth table; `assert_profile_embedding_allowed` with required on/off, granted/withdrawn/restricted; fail closed on read error) + `tests/integration/test_consent_gate_no_embedding.py` (required on, file `unspecified` -> run the speaker stage on a fixture: zero speaker docs; profile `unspecified` -> `update_profile_embedding` writes no profile doc; grant -> written; withdraw -> purged) + live: `tests/unit/live/test_live_profile_scope_consent.py` (scope SQL compiled contains the clause; parity with batch helper) | unit + DB/integration | red: no profile layer today |
| Withdrawal deletes the voiceprints | `tests/integration/test_consent_withdraw_purges.py` | DB/integration | red |
| Account erasure end to end leaves no personal data, with a report | extend `tests/integration/test_erasure_receipt_e2e.py` with a consent record, a DSR row, a ready export object: receipt `verified`, `s3.media.exports` deleted, `pg.voiceprint_consent_record` and `pg.data_subject_request` de-attributed (subject columns NULL, `message` blank) | DB/integration | red: stores unknown today |
| Retention settings run and are covered by tests | unit `tests/unit/privacy/test_privacy_retention_steps.py` (cutoffs, bounds, step isolation, disabled = no-op) + DB `tests/integration/test_privacy_retention_sweep.py` (expiry erase vs delete, held profile skipped, consent record deleted only past `retain_until`, export object removed, DSR rows) + unit `tests/unit/audit/test_audit_index_retention.py` (name parsing, floor, never wildcard) | unit + DB | red |
| Export round-trips | unit `tests/unit/privacy/test_export_archive_roundtrip.py` (models -> writer -> zip -> `model_validate_json` equal; transcript members parsed by `transcript_import` `opentranscribe_json` parser equal to the source v2 document) + DB `tests/integration/test_account_export_roundtrip.py` (seeded account: counts match DB, quarantined file excluded and listed, `export_locked` file masked, no secrets present: grep the archive for the seeded password hash, MFA secret, API key) | unit + DB | red |
| Docs describe each control and the defaults | `tests/unit/privacy/test_data_inventory_docs.py`, `tests/unit/privacy/test_privacy_presets_docs.py` (every preset key and value in `presets.md` equals `presets.PRESETS`) | unit | red (pages missing) |

### 10.2 Other tests per lane

- L1: `test_v498_migration_consistency.py`, `test_v499_migration_consistency.py` (down_revision,
  vendor-neutral, `assert_detected_at_or_after`; DB), `test_schema_detection_ladder.py` (unit),
  `test_privacy_settings_registry.py` (defaults equal today's behaviour, bounds, parse, one query:
  count statements), `test_privacy_presets.py` (each preset's values, diff, linked skipped when the
  capability is off, `expected_diff_sha256` mismatch 409), `test_privacy_settings_bounds_seam.py`
  (clamp, refuse, resolver raising), `test_privacy_rights_query_plans.py` (DB),
  `test_consent_record_guard.py` (DB: UPDATE refused, cascade pseudonymises, DELETE refused
  without the flag and before `retain_until`), `test_audit_protection_registry.py` and
  `test_erasure_inventory_coverage.py` stay green (DB), API `tests/api/test_admin_privacy_policy_settings.py`
  (GET shape, PUT partial, 422 bounds, super_admin only, preset apply audited; DB).
- L2: profile purge scope unit tests (scope validation, selection SQL compiled, residual keys),
  `tests/api/test_profile_withdraw_restrict.py` (owner, org admin, other user 404, support grant
  refused; DB), access log unit tests (gated, dedup, delete always recorded), `BeatEffect`
  classification test green.
- L3: notices (built-in parse, override precedence, sha of exact bytes, version reuse 409),
  `test_upload_consent_notice.py` (prepare/complete: 409 outdated, record written; DB),
  `test_profile_consent_grant.py` (DB), `test_shared_profile_policy.py` extended for
  `profile_sharing`, `test_privacy_voiceprint_decisions_batched.py` parity kept.
- L4: DSR transitions table test (unit), overdue/extension bounds (unit), API tests self/admin/org
  (DB), export-plane test green with the new routes (unit, walks the route table), 404
  concealment (another user's export/request uuid -> 404; DB), hold-freeze classification test
  (`test_hold_freeze_coverage.py`) updated for new write routes and tasks (unit).
- L5: vitest for `privacyDataTabs`, preset diff view, consent panel (controlled switch: a refused
  save leaves it truthful), upload notice; `npm run check:i18n`; e2e (wave):
  `backend/tests/e2e/test_privacy_data_rights.py` (apply EU-strict preset through the UI, see the
  switches change; request an export and download it; record a DSR; light/dark screenshots). E2E
  must not persist changes to dev data: restore the policy in teardown (`backend/tests/e2e/CLAUDE.md`).

## 11. Lane split

Each lane: its own worktree `.claude/worktrees/<lane>` on branch `fu/p1132-<lane>` from the
integration branch **after** the previous wave merged; share the main checkout's environment
(`ln -s /mnt/nvm/repos/transcribe-app/backend/venv backend/venv`; frontend `node_modules` via the
project's link script); one commit per concern, hooks on, never `--no-verify`, never push or
merge. Model: Sonnet, effort medium. Every lane first reads the CLAUDE.md files of the directories
it touches and the doc pages in section 12 for the packages it uses, and cites them in its report.

**Light checks only in a lane**: the lane's unit tests (`backend/venv/bin/pytest -q -m unit
<files>`), `scripts/dev/safe-precommit.sh run --files <touched paths>`, `scripts/dev/lane-check.sh`,
regenerate the contract if the `openapi-snapshot` hook asks (`TESTING=True
backend/venv/bin/python scripts/build/generate-openapi.py`, then `cd frontend && npm run
generate:api-types`). No Postgres, compose, integration, e2e, GPU, no `--all-files`, no full suite.
DB/integration tests are written and listed as "pending wave run".

Generated files (`backend/openapi.json`, `frontend/src/lib/api/generated/openapi.d.ts`, any
access-matrix output a hook regenerates) conflict between lanes by nature: the coordinator
resolves by regenerating after each merge, never by hand-merging.

Shared one-line registrations (anchored, so hunks are not adjacent): `backend/app/api/router.py`
(L2 after the `self_erasure.router` include; L3 after the `privacy.admin_router` include; L4 after
the `privacy.user_router` include), `backend/app/core/celery.py` include list (L2 after
`"app.tasks.privacy.voiceprint_retention",`; L4 after `"app.tasks.chat.chat_retention",`),
`backend/app/core/celery_routing.py` (L2 after `"privacy.voiceprint_retention_sweep"`; L4 at the end
of the utility block).

### Wave A

**L1 - Foundation: data model, repositories, settings layer, presets, admin API** (blocks all)

Creates:
`backend/alembic/versions/v498_add_voiceprint_consent_record.py`,
`backend/alembic/versions/v499_add_data_subject_request_and_export.py`,
`backend/app/models/voiceprint_consent_record.py`, `backend/app/models/data_subject_request.py`,
`backend/app/models/privacy_export.py`, `backend/app/db/schema_detect/privacy_rights.py`,
`backend/app/services/privacy/consent_record_queries.py`, `.../dsr_queries.py`,
`.../export_queries.py`, `.../profile_privacy_queries.py`, `.../settings_registry.py`,
`.../presets.py`, `.../settings_bounds.py`, `backend/app/services/privacy/CLAUDE.md` (module map
of the whole package incl. the modules L2-L4 will add, as planned here),
`backend/tests/unit/db/test_v498_migration_consistency.py`, `test_v499_migration_consistency.py`,
`test_privacy_settings_registry.py`, `test_privacy_presets.py`,
`test_privacy_settings_bounds_seam.py`, `test_privacy_rights_query_plans.py`,
`test_consent_record_guard.py`, `backend/tests/api/test_admin_privacy_policy_settings.py`.

Edits: `backend/app/models/speaker.py`, `backend/app/models/__init__.py`,
`backend/app/db/schema_detect/ladder.py`, `backend/tests/unit/tooling/test_schema_detection_ladder.py`
(+ `test_schema_detection_traps.py` if it lists eras), `backend/app/db/audit_protection.py`,
`backend/app/services/erasure_receipt/stores_pg.py`, `backend/app/services/erasure_receipt/inventory.py`
(`INVENTORY_VERSION`), `backend/app/core/constants.py`, `backend/app/auth/audit_events.py`,
`backend/app/auth/constants.py` (`CLOUD_SEAM_VERSION`), `backend/app/services/privacy/policy_admin.py`,
`backend/app/schemas/privacy.py`, `backend/app/api/endpoints/privacy/privacy.py` (admin routes only),
`backend/openapi.json`, `frontend/src/lib/api/generated/openapi.d.ts`,
`docs/design/v080_downstream_changes.md`, `backend/app/db/CLAUDE.md`, `backend/alembic/CLAUDE.md`.

Verify: `backend/venv/bin/pytest -q -m unit backend/tests/unit/tooling/test_schema_detection_ladder.py
backend/tests/unit/privacy/test_privacy_settings_registry.py backend/tests/unit/privacy/test_privacy_presets.py
backend/tests/unit/privacy/test_privacy_settings_bounds_seam.py backend/tests/unit/db/test_audit_protection_registry.py`
(the registry test may need DB: then list it as wave), `scripts/dev/lane-check.sh`,
`scripts/dev/safe-precommit.sh run --files <touched>`. Pending wave: migration consistency, guard,
query plans, API test, `./opentr.sh reset dev`-path and restart-path migration (coordinator).

### Wave B (parallel, after L1 merged)

**L2 - Profile lifecycle, deletion, retention, access log**

Creates: `backend/app/services/privacy/profile_lifecycle.py`, `.../retention_steps.py`,
`backend/app/tasks/privacy/privacy_retention.py`, `backend/app/api/endpoints/privacy/speaker_profile_privacy.py`,
`backend/app/schemas/profile_privacy.py`, tests: `tests/unit/privacy/test_privacy_purge_profile_scope.py`,
`tests/unit/privacy/test_privacy_retention_steps.py`, `tests/unit/audit/test_audit_index_retention.py`,
`tests/unit/audit/test_profile_access_log.py`, `tests/api/test_profile_withdraw_restrict.py`,
`tests/api/test_profile_delete_storage_failure.py`, `tests/integration/test_profile_delete_every_copy.py`,
`tests/integration/test_profile_survives_file_delete.py`, `tests/integration/test_consent_withdraw_purges.py`,
`tests/integration/test_privacy_retention_sweep.py`.

Edits: `backend/app/services/privacy/purge.py`, `purge_voiceprints.py`, `purge_residual.py`,
`backend/app/tasks/privacy/privacy_purge_task.py` (only if scope serialization needs it),
`backend/app/api/endpoints/speakers/speaker_profiles.py` (delete route -> lifecycle service, 202; view
events), the other `speaker_profiles_*.py` read routes (view events only),
`backend/app/services/audit/content_audit.py` (`GATED_EVENTS`), `backend/app/tasks/audit/audit_retention.py`,
`backend/app/core/celery_beat.py`, `backend/app/core/celery.py`, `backend/app/core/celery_routing.py`,
`backend/app/services/erasure_receipt/stores_external.py`, `destroy_extras.py`,
`backend/app/api/router.py`, `backend/app/tasks/CLAUDE.md`,
`docs-site/docs/developer-guide/privacy-controls-internals.md`,
`docs-site/docs/operations/gdpr-erasure.md`, `docs-site/docs/operations/audit-integrity.md`,
`backend/tests/unit/holds/test_hold_freeze_coverage.py` classifications for its new routes/tasks,
generated contract files.

Verify: unit tests above, `tests/unit/holds/test_hold_freeze_coverage.py`, `tests/unit/core/test_beat_entry_effects.py`, lane-check, precommit on files. Pending wave: the
`tests/api` and `tests/integration` files above, `test_erasure_receipt_e2e.py`.

**L3 - Consent records, notices and the gate (batch and live)**

Creates: `backend/app/services/privacy/notices.py`, `.../consent_service.py`,
`.../profile_consent_gate.py`, `backend/app/privacy_templates/voiceprint-upload-statement.md`,
`us-biometric-release.md`, `eu-art9-explicit-consent.md`,
`backend/app/api/endpoints/privacy/privacy_consent.py`, `backend/app/schemas/privacy_consent.py`,
tests: `tests/unit/privacy/test_privacy_notices.py`, `tests/unit/privacy/test_profile_consent_gate.py`,
`tests/unit/live/test_live_profile_scope_consent.py`, `tests/api/test_upload_consent_notice.py`,
`tests/api/test_profile_consent_grant.py`, `tests/integration/test_consent_gate_no_embedding.py`.

Edits: `backend/app/services/privacy/policy.py`, `consent.py` (docstring), `file_consent.py`,
`backend/app/services/access/permission_service.py` (`get_matchable_profile_ids`),
`backend/app/services/live/profile_scope_queries.py`,
`backend/app/services/opensearch_service/profiles.py`,
`backend/app/services/speakers/profile_embedding_service.py`,
`backend/app/api/endpoints/files/prepare_upload.py`, `complete_upload.py`, `voiceprint_consent.py`, `backend/app/schemas/file_consent.py`,
`backend/app/schemas/privacy.py` **only** for `UserLockLayer`/`locked_by` gaining `"profile"`
(coordinate: L1 owns this file in Wave A, so L3 is its only Wave-B editor),
`backend/app/api/router.py`, `backend/tests/api/test_shared_profile_policy.py`,
`docs-site/docs/features/privacy-controls.md`, `backend/app/services/live/CLAUDE.md`
(profile clause), generated contract files.

Verify: unit tests above, `tests/unit/privacy/test_privacy_voiceprint_decisions_batched.py`,
`tests/unit/transcription/test_pipeline_plan_privacy.py`, `tests/unit/privacy/test_privacy_file_consent.py`,
`tests/unit/tooling/test_voiceprint_change_publishers.py`, lane-check, precommit on files. Pending wave:
API and integration files above, live e2e.

**L4 - Data subject requests and JSON export (closes #796 too)**

Creates: `backend/app/services/privacy/dsr_service.py`,
`backend/app/services/privacy/export/__init__.py`, `archive_schema.py`, `collect.py`,
`writer.py`, `service.py`, `backend/app/tasks/privacy/privacy_export_task.py`,
`backend/app/api/endpoints/privacy/privacy_rights.py` (self, admin and org-admin routers for exports and
requests), `backend/app/schemas/privacy_rights.py`, tests:
`tests/unit/privacy/test_dsr_transitions.py`, `tests/unit/privacy/test_export_archive_roundtrip.py`,
`tests/unit/privacy/test_export_writer_bounds.py`, `tests/api/test_privacy_requests_api.py`,
`tests/api/test_privacy_exports_api.py`, `tests/integration/test_account_export_roundtrip.py`.

Edits: `backend/app/core/constants.py` **only** the export block (`PRIVACY_EXPORT_MAX_BYTES`,
`DSR_MAX_EXTENSION_DAYS`; L1 has merged, L4 is the only Wave-B editor of constants),
`backend/app/core/celery.py`, `backend/app/core/celery_routing.py`, `backend/app/api/router.py`,
`backend/tests/unit/startup/test_export_plane_resolves_a_policy.py` (only if a route is EXEMPT with a
reason; the export routes must reach the resolver instead), `backend/tests/unit/holds/test_hold_freeze_coverage.py`
(its new write routes and task; coordinate with L2 by adding entries in a separate block),
generated contract files.

Verify: unit tests above, `tests/unit/startup/test_export_plane_resolves_a_policy.py`,
`tests/unit/holds/test_hold_freeze_coverage.py`, lane-check, precommit on files. Pending wave: API and
integration files.

### Wave C (after Wave B merged)

**L5 - Frontend, i18n and compliance docs**

Creates: `frontend/src/components/settings/PrivacyDataSection.svelte` (shell),
`frontend/src/components/settings/privacyData/` (`PolicyTab.svelte`, `PresetPicker.svelte`,
`PresetDiffDialog.svelte`, `NoticeEditor.svelte`, `ConsentTab.svelte`, `RetentionTab.svelte`,
`RequestsTab.svelte`, `RequestDialog.svelte`, `MyDataTab.svelte`, `ExportPanel.svelte`, each with
a test where it has logic), `frontend/src/components/privacy/ProfileConsentPanel.svelte`,
`frontend/src/lib/settings/privacyDataTabs.ts` (+ test), `frontend/src/lib/api/privacyRights.ts`
(+ test), the docs files of section 9 marked L5, `backend/tests/unit/privacy/test_data_inventory_docs.py`,
`backend/tests/unit/privacy/test_privacy_presets_docs.py`, `backend/tests/e2e/test_privacy_data_rights.py`.

Edits: `frontend/src/components/settings/SettingsModal.svelte` (nav row, `SECTION_MIN_ROLE`),
`frontend/src/lib/settings/sectionLoaders.ts`, `sectionAliases` file, `privacyRedactionTabs.ts`
(+ test), `PrivacyRedactionSettings.svelte` (remove `InstancePrivacyCard`),
`SpeakerIdentificationSection.svelte` (remove `UserPrivacyCard`), `UserProfileSettings.svelte`
(remove `AccountErasureCard`), `components/upload/UploadStepSpeakers.svelte` (+ test),
`routes/speakers/+page.svelte`, the speaker profile components that host the panel and the delete
flow, `$lib/api/privacy.ts`, `$lib/i18n/auditEventKeys.ts`, all 12 `frontend/src/lib/i18n/locales/*.json`,
`frontend/src/components/privacy/CLAUDE.md`, `frontend/src/components/settings/CLAUDE.md`,
`docs-site/sidebars.ts`.

Verify: `cd frontend && npx vitest run <touched tests>` via the project script, `npm run
check:i18n`, `scripts/dev/safe-precommit.sh run --files <touched>`, lane-check. Open the new section
in a browser on the coordinator's stack is a **wave** step (`DISPLAY=:11`), with screenshots in
light and dark. Pending wave: e2e file, `npm run check`, `npm run build`.

### Coordinator wave runs (once per wave, on the merged integration tree)

- Wave A: `./opentr.sh start dev` (migrations on startup over the existing DB) and the reset path
  `./opentr.sh reset dev` **only on a `--fresh` stack** (`./opentr.sh start dev --fresh p1132`),
  then `scripts/test/run-backend-tests.sh` on the L1 pending files, `scripts/dev/safe-precommit.sh run
  --all-files` and `--hook-stage pre-push`.
- Wave B: `./scripts/test/run-integration-tests.sh` (covers unit/API, integration, schema drift), plus
  the L2-L4 pending files.
- Wave C: `./scripts/test/run-dev-tests.sh --full` (backend gate + e2e + frontend check), the new e2e
  file headed once with `DISPLAY=:11` for screenshots, `npm run check` + `npm run build`.
- Phase exit: an Opus review of the test/CI pipeline as the global rules require.

## 12. Documented patterns and libraries (pinned versions)

| Need | Library / pattern (pinned) | Doc page lanes must read | Custom code and why |
|---|---|---|---|
| Schema change | Alembic 1.20.1 `op.execute` raw SQL (repo rule: idempotent SQL, descriptive ids) | https://alembic.sqlalchemy.org/en/latest/ops.html#alembic.operations.Operations.execute | none beyond the repo's revision conventions |
| Fast column add, constraint validation | PostgreSQL ALTER TABLE: constant DEFAULT is catalog-only; `ADD CONSTRAINT ... NOT VALID` + `VALIDATE CONSTRAINT` takes a weaker lock | https://www.postgresql.org/docs/16/sql-altertable.html (Notes) | none |
| Append-only evidence with pseudonymisation | PL/pgSQL row triggers | https://www.postgresql.org/docs/16/plpgsql-trigger.html | the guard function, copied from v451's proven `legal_acceptance` guard; justification: the evidence must survive application bugs, which only a DB guard gives |
| Keyset paging (no OFFSET) | SQLAlchemy 2.0.58 `select().where(id < :after).order_by(id.desc()).limit(n)` | https://docs.sqlalchemy.org/en/20/orm/queryguide/select.html ; https://www.postgresql.org/docs/16/queries-limit.html (OFFSET rows are still computed) | a 20-line cursor codec (base64 of the id) shared in `dsr_queries` and `export_queries` |
| Upsert to collapse duplicate exports | PostgreSQL `INSERT ... ON CONFLICT DO NOTHING` on a partial unique index; SQLAlchemy `postgresql.insert().on_conflict_do_nothing(index_elements=..., index_where=...)` | https://docs.sqlalchemy.org/en/20/dialects/postgresql.html#insert-on-conflict-upsert | none |
| Periodic jobs | Celery 5.7.0 beat schedule (existing `core/celery_beat.py`), `soft_time_limit`/`time_limit`, `acks_late`, `autoretry_for` + `retry_backoff` | https://docs.celeryq.dev/en/stable/userguide/periodic-tasks.html ; https://docs.celeryq.dev/en/stable/userguide/tasks.html#Task.acks_late ; https://docs.celeryq.dev/en/stable/userguide/workers.html#time-limits | none |
| Voiceprint deletion in OpenSearch | opensearch-py 3.2.0; delete-by-query with `refresh=true`, `conflicts=proceed` (existing purge helpers) | https://docs.opensearch.org/latest/api-reference/document-apis/delete-by-query/ | none; the purge pipeline already wraps it and measures residuals |
| Audit index retention | OpenSearch delete-index API, one concrete index per call | https://docs.opensearch.org/latest/api-reference/index-apis/delete-index/ ; considered ISM https://docs.opensearch.org/latest/im-plugin/ism/index/ | ISM rejected: the 365-day floor and the env value must be enforced in our code (same rule as `audit_prune`), ISM ages by index creation not by the month's last event, and a managed OpenSearch may lack the plugin. The sweep is ~40 lines |
| Object delete and download | MinIO Python SDK 7.2.20 `fput_object` (multipart), `remove_object` with version ids, `presigned_get_object` (through `minio_service` helpers) | https://min.io/docs/minio/linux/developers/python/API.html | none |
| Archive | Python `zipfile` (`ZipFile.open(name, "w", force_zip64=True)` streams a member) | https://docs.python.org/3/library/zipfile.html | none |
| Archive schema and round trip | Pydantic 2.14.3 `model_dump_json` / `model_validate_json`; existing `TranscriptExportV2` + `transcript_import` `opentranscribe_json` parser | https://docs.pydantic.dev/latest/concepts/json/ | none |
| View audit dedup | existing `services/content_audit.py` | `backend/app/services/CLAUDE.md` | none |
| Frontend | Svelte 5.58 runes, SvelteKit, i18next 27, the settings standard | https://svelte.dev/docs/svelte/what-are-runes ; `frontend/src/components/settings/notes/settings-standard.md` | none |

## 13. Risks and owner confirmations

Risks:
1. **Delete route status change** (204 -> 202): every caller (frontend speakers page, e2e
   helpers, `opentranscribe-cloud` if it calls it) must follow the task. Recorded in the downstream
   doc. Alternative kept in reserve: keep 204 and run the purge after commit; rejected because the
   report would then be unreachable.
2. **Turning on profile consent required hides every existing profile from matching** (all are
   `unspecified`). Deliberate and documented (same as the upload switch). The preset preview
   states the count of profiles and files affected.
3. **Migrations on populated tables**: `speaker_profile` column adds are catalog-only; the FK and
   CHECK use `NOT VALID` + `VALIDATE` under a 30 s lock timeout. No change to `media_file`.
4. **Notices in English only**: legal text is not machine-translated; operators override. Flagged
   in the UI and docs.
5. **Lane conflicts** on generated files and one-line registrations: handled by anchors and
   regeneration (section 11).
6. **v497 chain**: if L566 is not merged first, L1 chains to v496 and the coordinator re-chains.
7. **Export size**: a large account can take long; the 10 GiB cap fails loudly; the task is
   idempotent and bounded in time.

Owner confirmations (each has a default the lanes follow unless told otherwise):
1. Preset values in section 5.2, especially `us_biometric` profile expiry 365 days (the stricter
   of CUBI and BIPA) and `eu_strict` `delete_profile` on expiry. Default: as written.
2. Presets do not switch on automatic deletion of recordings or chats (D9). Default: as written.
3. Raw voiceprint vectors are not exported (D7). Default: as written.
4. Terms clause "no model training on customer voice data" (audit row 23) has to be added in
   `attevon-llc/legal` and re-vendored; this repo cannot edit it.
