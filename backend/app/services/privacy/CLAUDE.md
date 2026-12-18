# app/services/privacy — the voiceprint/gender policy and the privacy-rights layer

The policy rules (layers, purge, file consent) are summarised in `app/services/CLAUDE.md`
("Privacy policy"); the plan for issue #1132 is `docs/design/1132_privacy_controls_plan.md`.
This file is the module map and the rules that bind it.

## Rules

- **Every error path denies.** A layer read that fails denies exactly the scopes that read it;
  the decision modules keep the savepoints and every fail-closed `except`.
- **SQL lives only in the `*_queries.py` repository modules**: session first, never commit, ids
  bound as one `ANY(array)`, lists paged by the opaque keyset cursor in `app/db/keyset.py`
  (newest first, never `OFFSET`). Every query has a plan test (`tests/unit/privacy/test_privacy_rights_query_plans.py`,
  `tests/unit/privacy/test_purge_voiceprints_plans.py`, `test_purge_queries_plans.py`,
  `tests/unit/privacy/test_privacy_sql_plans.py`) and a statement-count test.
- **Switching a layer off HIDES; only `purge.py` deletes**, and a switch never authorises a purge
  (profile purge reasons: `withdrawal`, `profile_delete`, `retention`).
- A preset never writes file or chat retention (`RECOMMENDATIONS` only); `apply` refuses 409
  `preset_diff_changed` when its diff moved.
- Raw voiceprint vectors are **never exported** (D7). The person's policy is resolved at run time,
  never carried in the Celery message; `export_locked` wins; reveal is never requested; a pending
  scan or unreadable policy withholds a transcript (listed in `manifest.exclusions`).
- `settings_bounds.py` fails closed for the `*_consent_required` switches only
  (`CLOUD_SEAM_VERSION` 15).
- Notice text is hashed (sha256 over the exact text served); a version number is never reused.
- A refused DSR PATCH writes nothing: every refusal is decided from the loaded row before the
  first write; links are checked against the request's subject (`link_mismatch`, one answer for
  unknown and foreign).

## Policy (#1280, #1279, #1356)

- `policy.py`: THE decision, platform > instance > organization > user > file > profile > consent
  hooks. `gates.py` is the Celery-stage form, `redact_view.py` shapes a response, `consent.py` is
  the extension hook seam, `file_consent.py` the per-file consent write side, `policy_admin.py` the
  org layer, user switch and purge start.
- Purge: `purge.py` (one pass), `purge_scope.py`, `purge_report.py`, `purge_voiceprints.py`,
  `purge_residual.py`, `purge_pending.py`, `purge_file_guard.py`, `measure.py`, `label_reindex.py`,
  `identity_reverify.py`, `migration_scope.py`, `purge_profile_scope_queries.py`.
- GDPR erasure ledger: `ledger.py` (the only writer of `erasure_ledger` rows), `ledger_journal.py`
  (journal outside the database), `ledger_queries.py`.

## Settings layer (#1132 L1)

- `settings_registry.py`: `PRIVACY_SETTINGS` (one entry per `privacy.*` key), `read_privacy_settings`
  (ONE query), `validate_update` (422), `check_bounds` (409 `bound_by_platform`),
  `write_privacy_settings` (the ONE writer). Keys and defaults: `core/privacy_defaults.py`; the
  three original switches stay in `core/constants/`.
- `settings_linked.py` (settings another screen owns), `settings_bounds.py` (platform seam),
  `presets.py` (`self_hosted_default`, `us_biometric`, `eu_strict`), `settings_admin.py`
  (`/api/admin/privacy-policy` responses), `settings_values.py` (typed `int_setting`).

## Profile lifecycle, retention, access log (#1132 L2)

- `profile_lifecycle.py` (`withdraw`, `set_restricted`, `delete_profile`, expiry, purge dispatch),
  `profile_authority.py` (`require_manageable_profile`: owner, org admin or platform role, else 404),
  `retention_steps.py` (the four bounded steps of `tasks/privacy/privacy_retention.py`),
  `profile_access_log.py` (`content.speaker_profile.view` through `content_audit`).

## Exports and data subject requests (#1132, #796, L4)

- `export/`: `archive_schema.py` (ZIP of JSON members, `manifest.json` last; transcripts are the
  `opentranscribe.transcript` v2 document, re-importable through `transcript_import`),
  `collect.py` (gates, pinned by `tests/unit/privacy/test_export_collect_gates.py`), `builder.py` (each
  page its own short session; none open during upload), `writer.py` (streamed ZIP64, size cap
  `PRIVACY_EXPORT_MAX_BYTES`, never truncated), `runner.py` (idempotent), `service.py` (dedupe on
  `uq_privacy_export_active`, 10-minute presign, dispatch AFTER the commit).
- `dsr_service.py` (`received -> in_progress -> completed | rejected`, `cancelled`, one extension
  of at most `DSR_MAX_EXTENSION_DAYS`), `rights_audit.py` (five events).
- Routes: `api/endpoints/privacy/privacy_rights.py`, wire shapes `schemas/privacy_rights.py`;
  worker `tasks/privacy/privacy_export_task.py` (`privacy.export_build`, utility queue, `acks_late`).

## Consent (#1132 L3)

- `profile_consent_gate.py`: the profile layer (`profile_consent_clause` is the one SQL clause,
  `allows` its Python twin; an unreadable setting reads as required). `policy.py` wraps it
  (`filter_consented_profiles`, `profile_decision`, `assert_profile_embedding_allowed`, the write
  backstop in `opensearch_service/profiles.py`). A no-op under default settings.
- `notices.py` (three templates in `app/privacy_templates/`, "Template, not legal advice; counsel
  to review"; `require_current` gives 409 `consent_notice_outdated`), `consent_service.py` (the
  writer of consent evidence), `consent_admin.py`. Routes: `api/endpoints/privacy/privacy_consent.py`,
  codes in `api/consent_errors.py`.
