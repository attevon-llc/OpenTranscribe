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
- `purge.py`, `purge_voiceprints.py`, `purge_residual.py`, `purge_pending.py`, `purge_file_guard.py`,
  `measure.py`, `label_reindex.py`, `identity_reverify.py`, `migration_scope.py`.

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
  `latest_for_profile`, `records_for_profile_page`, `records_for_file_page`,
  `profiles_by_state_page`, `consent_counts_for_owner`, `expired_records_batch`,
  `delete_expired_records` (sets the guard's sweep switch LOCAL), `subject_uuid_of_profile`.
- `dsr_queries.py` — `insert_request`, `get_request` (scoped), `requests_page`,
  `requests_for_subject_page`, `overdue_page`, `transition` (conditional UPDATE, None on a lost
  race), `expired_closed_batch`, `delete_batch`.
- `export_queries.py` — `insert_or_get_active` (ON CONFLICT on `uq_privacy_export_active`),
  `get_for_owner`, `get_by_uuid`, `page_for_owner`, `mark_running` / `mark_ready` / `mark_failed` /
  `mark_expired`, `due_expiry_batch`, `stale_running_batch`.
- `profile_privacy_queries.py` — `stale_profiles_batch` (skips profiles named on a held file),
  `profile_ids_linked_speakers`.
- `id_cursor.py` — the opaque keyset cursor (`encode_cursor`, `decode_cursor`, `clamp_limit`,
  `next_cursor`); lists page newest first, never `OFFSET`.
- Every function above has a plan test in `tests/unit/test_privacy_rights_query_plans.py`.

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

## Planned by the #1132 plan (Wave B/C)

- *(planned, L2)* `profile_lifecycle.py` (withdraw, restrict, delete with report), `retention_steps.py`
  (profile expiry, consent records, exports, request log), the `profile` purge scope.
- *(planned, L4)* `dsr_service.py`, `export/` (archive schema, collect, writer, service).
