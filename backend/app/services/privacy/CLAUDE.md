# app/services/privacy — the voiceprint/gender policy and the privacy-rights layer

The policy rules (layers, purge, file consent) are summarised in `app/services/CLAUDE.md`
("Privacy policy"); the plan for issue #1132 is `docs/design/1132_privacy_controls_plan.md`.
This file is the module map. Modules marked *(planned, lane)* do not exist yet.

## Policy (issues #1280, #1279, #1356)

- `policy.py` — THE decision: platform > instance > organization > user > file > consent hooks;
  every error denies. #1132 adds a **profile** layer here (L3).
- `gates.py` — the Celery-stage form of the decision. `redact_view.py` — shaping a response.
- `consent.py` — the extension hook seam (unchanged by #1132).
- `file_consent.py` — the per-file consent write side (prepare / complete / owner PATCH).
- `policy_admin.py` — the org layer, the user switch and starting a purge; its
  `read_instance_policy` is a thin caller of `settings_registry` (the instance write path is
  `settings_registry.write_privacy_settings`, through `settings_admin`).
- `purge.py` (one pass), `purge_scope.py` (targets, reasons, `PurgeScope`, per-store outcome; a
  leaf), `purge_report.py` (audit events and the status record), `purge_voiceprints.py` (its SQL is
  `purge_voiceprints_queries.py`: session first, never commits, id lists bound as one
  `ANY(array)`; plan tests `tests/unit/privacy/test_purge_voiceprints_plans.py`),
  `purge_residual.py`, `purge_pending.py`, `purge_file_guard.py`, `measure.py`, `label_reindex.py`,
  `identity_reverify.py`, `migration_scope.py`. The rest of the purge's SQL is repository modules
  (session first, never commits, ids bound as one `ANY(array)`): `purge_queries.py` (also the one
  `rowcount` and `id_in` every purge repository uses), `purge_residual_queries.py`,
  `purge_pending_queries.py`, `purge_file_guard_queries.py`, `purge_scope_queries.py`; plans:
  `tests/unit/privacy/test_purge_queries_plans.py`, statement counts:
  `test_purge_queries_statement_count.py`.
- The GDPR erasure ledger: `ledger.py` (the only writer of `erasure_ledger` rows),
  `ledger_journal.py` (the journal outside the database), `ledger_queries.py` (its reads).

## Settings layer (#1132, L1)

- `settings_registry.py` — `PRIVACY_SETTINGS` (one `PrivacySetting` per `privacy.*` key: kind,
  coded default, bounds, choices, group). `read_privacy_settings(db)` (ONE query, defaults, platform
  clamp), `validate_update(fields)` (422 `PrivacySettingError`), `check_bounds(changes, bounds)`
  (409 `bound_by_platform`), `write_privacy_settings(db, changes, actor_user_id=)` (the ONE writer;
  clears the write backstop, records a label resync on the voiceprint switch). Keys and defaults of
  the new settings: `core/privacy_defaults.py`; the three original switches stay in `core/constants.py`.
- `settings_linked.py` — `LINKED_SETTINGS`: retention/erasure/access-log settings another screen
  edits, read through their owners (`read_linked_settings`); a preset writes only the two marked
  `preset_writable` (`write_linked_setting`).
- `settings_bounds.py` — the platform seam (`set_privacy_settings_bounds_resolver`,
  `CLOUD_SEAM_VERSION` 15). Fails closed for the `*_consent_required` switches only.
- `presets.py` — `PRESETS` (`self_hosted_default`, `us_biometric`, `eu_strict`), `preview` (diff +
  `diff_sha256`), `apply` (refuses 409 `preset_diff_changed` when the diff moved), `preset_state`
  ("changed since applied"). Never writes file or chat retention (`RECOMMENDATIONS` only).
- `settings_admin.py` — what `GET|PUT /api/admin/privacy-policy` and the preset routes return.

## Repository layer (#1132, L1) — SQL only here, helpers never commit

- `consent_record_queries.py` — `insert_record`, `set_profile_consent`, `set_profile_restricted`,
  `latest_for_profile`, `records_for_profile_page`,
  `profiles_by_state_page`, `consent_counts_for_owner`, `expired_records_batch`,
  `delete_expired_records` (sets the guard's sweep switch LOCAL).
- `dsr_queries.py` — `insert_request`, `get_request` (scoped), `requests_page`,
  `requests_for_subject_page`, `overdue_page`, `transition` (conditional UPDATE, None on a lost
  race), `expired_closed_batch`, `delete_batch`.
- `export_queries.py` — `insert_or_get_active` (ON CONFLICT on `uq_privacy_export_active`),
  `get_for_owner`, `get_by_uuid`, `page_for_owner`, `mark_running` / `mark_ready` / `mark_failed` /
  `mark_expired`, `due_expiry_batch`, `stale_running_batch`.
- `profile_privacy_queries.py` — `stale_profiles_batch` (skips profiles named on a held file),
  `profile_ids_linked_speakers`.
- Policy-side repositories (BE-9a.2r; session first, never commit; plans and statement counts in
  `tests/unit/privacy/test_privacy_sql_plans.py`, `test_privacy_statement_counts.py`):
  `policy_queries` (the stored layers, file consent and scope), `redact_view_queries` (file scopes,
  off-scope files, gender vote), `settings_queries`, `label_reindex_queries`, `policy_admin_queries`,
  `profile_consent_queries`, `migration_scope_queries`. The decision modules keep the savepoints and
  every fail-closed `except`; a layer read that fails denies exactly the scopes that read it.
- The lists' opaque keyset cursor is `app/db/keyset.py` (`decode_id_cursor`, `next_id_cursor`,
  `clamp_limit`); lists page newest first, never `OFFSET`.
- Every function above has a plan test in `tests/unit/privacy/test_privacy_rights_query_plans.py`.

## Profile lifecycle, retention and the access log (#1132, L2)

- `purge_profile_scope_queries.py` — the `profile` purge scope's SQL (`PurgeScope(kind="profile")`: the
  profile, plus the speakers linked to it as snapshotted at request time; held and quarantined files
  excluded). Reasons: `withdrawal`, `profile_delete`, `retention`; a switch never authorises it.
- `profile_lifecycle.py` — `withdraw` (state + append-only record in one transaction, then the purge;
  idempotent), `set_restricted`, `delete_profile` (avatar first and verified, the old row-level work,
  then the purge: its status is the deletion report), `expire_profile_voiceprints`,
  `dispatch_profile_purge` (no person: the sweep).
- `profile_authority.py` — `require_manageable_profile`: owner, org admin or platform role, else 404.
- `retention_steps.py` — the four steps of `tasks/privacy_retention.py` (profile expiry, consent
  records, export archives, request log), each bounded to 200 rows.
- `profile_access_log.py` — `content.speaker_profile.view` through `content_audit` (opt-in, dedup,
  one event per list).

## Exports and data subject requests (#1132, #796, L4)

- `export/archive_schema.py` — the documents of an archive (a ZIP of JSON members; `manifest.json`
  is written last). Transcripts are the existing `opentranscribe.transcript` v2 document, so every one
  re-imports through `transcript_import`. Raw voiceprint vectors are never exported (D7).
- `export/collect.py` — one page of rows -> documents. The transcript gates live here and are pinned
  by `tests/unit/privacy/test_export_collect_gates.py`: the person's policy resolved at run time (never in the
  Celery message), `export_locked` wins, reveal is never requested, a pending scan or an unreadable
  policy withholds the transcript (listed in `manifest.exclusions`), trashed/quarantined files are
  `unavailable`, only the person's own comments, held files are exported.
- `export/builder.py` — pages by id, each page in its own short session; no session is open during
  the upload. `export/writer.py` — streamed ZIP64, SHA-256 and size cap while writing
  (`PRIVACY_EXPORT_MAX_BYTES`), never a truncated archive. `export/runner.py` — claim, build, upload
  (`exports/<user uuid>/<export uuid>.zip`), record; idempotent. `export/service.py` — request (dedupe on
  `uq_privacy_export_active`), presign (10 minutes), dispatch AFTER the commit.
- `export_collect_queries.py` and `dsr_link_queries.py` — the repository reads of the above (plan test:
  `tests/unit/privacy/test_privacy_export_query_plans.py`). `settings_values.py` — typed `int_setting`.
- `dsr_service.py` — the request workflow: `received -> in_progress -> completed | rejected`, `cancelled`
  by the subject, one extension (at most `DSR_MAX_EXTENSION_DAYS`), links checked against the request's
  subject (`link_mismatch`, one answer for unknown and foreign). Every refusal is decided from the loaded
  row before the first write, so a refused PATCH writes nothing. `rights_audit.py` — the five events.
- Routes: `api/endpoints/privacy_rights.py` (`/privacy/me/*`, `/admin/privacy/*`, `/org-admin/privacy/*`),
  wire shapes `schemas/privacy_rights.py`; the worker is `tasks/privacy_export_task.py`
  (`privacy.export_build`, utility queue, `acks_late`).

## Consent (#1132, L3)

- `profile_consent_gate.py` — the **profile layer** of the gate: `profile_consent_clause(required)`
  (the one SQL clause, batch and live), `allows` (its Python twin), `consented_ids`,
  `profile_allowed`, `sharing_granted_ids`, `profile_consent_required` (fresh, an unreadable setting
  reads as required). `policy.py` wraps it: `filter_consented_profiles`, `profile_decision`
  (`locked_by="profile"`), `assert_profile_embedding_allowed` (the write backstop in
  `opensearch_service/profiles.py`), and `filter_shareable_profiles` asks for a `profile_sharing`
  grant while that switch is on. A no-op under the default settings.
- `notices.py` — the three shipped templates (`app/privacy_templates/`, "Template, not legal
  advice; counsel to review"), an operator's override, `require_current` (409
  `consent_notice_outdated`). sha256 over the exact text served; a version number is never reused.
- `consent_service.py` — the writer of consent evidence: `record_file_consent` (called by
  `file_consent` on every state change), `grant_profile_consent`, `notice_for_file_grant`,
  `publish_scope_changed`. Withdrawal is `profile_lifecycle.withdraw`. `consent_admin.py` builds
  the read responses; `profile_authority.py` (L2) says who may manage a profile.
- Routes: `api/endpoints/privacy_consent.py`; the 409/422 codes are `api/consent_errors.py`.
