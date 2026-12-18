# v0.8.0: changes relevant to derived deployments

For anyone who packages, extends or operates OpenTranscribe as the base of their own deployment
(custom images, an overlay of extension modules, a capability resolver, automation against the
API). This lists what changed between `v0.7.x` and `v0.8.0` at the boundaries such a deployment
touches. User-facing release notes are in `CHANGELOG.md`. The v0.7.0 equivalent is
`docs/design/v070_downstream_changes.md`.

## 1. Service tokens (issue #1393)

No import path moved and `CLOUD_SEAM_VERSION` is unchanged; these are behaviour changes at the
authentication seam.

| Change | Effect on a derived deployment |
|---|---|
| A bearer value starting `otst_` is a service token and is resolved before the external-verifier seam in `get_current_user`, `get_optional_current_user` and the WebSocket handshake. | A registered external verifier never receives such a value. A verifier whose own tokens start with `otst_` would never be consulted; choose another prefix. |
| `get_current_user` gained a defaulted keyword parameter `security_scopes: SecurityScopes`. | Direct callers that pass keyword arguments keep working. A route declared with plain `Depends` refuses service tokens (closed by default). |
| `auth_type = 'service'` is admitted by `ck_user_auth_type_valid` and `ck_user_invitation_auth_type_valid` (v473) but is not in `VALID_AUTH_TYPES`. | An edition that widens these CHECKs for its own provider must keep `'service'` in its value set. Never assign it to a person. |
| New CHECK `ck_user_service_account_shape` on `user`. | An extension that writes `user` rows directly cannot give a service account a password, a role above `user` or an IdP identity. |
| `EXTERNAL_AUTH_NO_PASSWORD` now lives in `app.core.auth_types`. | `app.auth.constants.EXTERNAL_AUTH_NO_PASSWORD` is still exported (same value). |
| New table `service_token` (FK `owner_user_id` `ON DELETE CASCADE`). | Deleting a service account deletes its tokens. |
| Migration `v473_add_service_tokens`; its downgrade refuses while any service account exists. | Delete service accounts before downgrading past v473. |

Reserved scope names, not issued yet: `media:stream`, `media:live-read` (live transcription).
Service tokens are for external callers acting as one owner; internal service-to-service hops
(for example a media engine calling back into the API) must not use them.

## 2. Privacy rights: consent records, data subject requests, exports, settings layer (issue #1132)

`CLOUD_SEAM_VERSION` 14 -> 15: one new seam, no import path moved.

| Change | Effect on a derived deployment |
|---|---|
| New seam `app.services.privacy.settings_bounds`: `PrivacySettingsBounds(by_key={key: SettingBound(minimum, maximum, forced, reason)})`, resolver `(db, organization_id)` returning a `PrivacySettingsBounds` or `None`, `set_privacy_settings_bounds_resolver` / `reset_privacy_settings_bounds_resolver`. | An edition can cap, floor or force any `privacy.*` setting (for example a maximum retention per tier). A read clamps to the bound, a write or a preset outside it is refused 409 `bound_by_platform`, and `GET /api/admin/privacy-policy` lists the bounds. A resolver that raises or returns another shape forces the `*_consent_required` switches on and bounds nothing else. Core registers none. |
| The settings registry (`app.services.privacy.settings_registry.PRIVACY_SETTINGS`) carries `org_overridable` (false for every key today). | An organization layer for the new keys can be added later without changing the registry's shape. |
| `GET` and `PUT /api/admin/privacy-policy` return `PrivacyPolicyAdmin`: the three existing booleans unchanged, plus `settings`, `linked`, `preset`, `bounds`. `PUT` also accepts `settings` (partial). New `GET /api/admin/privacy-policy/presets` and `POST /api/admin/privacy-policy/presets/{name}/apply`. | A client that reads the three booleans keeps working. |
| Migration `v498_add_voiceprint_consent_record`: table `voiceprint_consent_record` with its own guard `trg_voiceprint_consent_record_guard` (append-only; FK SET NULL pseudonymises; DELETE only under `opentranscribe.consent_retention_sweep = 'on'` after `retain_until`; registered in `app.db.audit_protection.PROTECTED_TABLES`), and `speaker_profile.consent_state`, `consent_record_id`, `restricted_at`. Its downgrade refuses while any record exists unless `OT_ALLOW_CONSENT_DOWNGRADE=1`. | An extension that writes `speaker_profile` rows directly gets `consent_state = 'unspecified'`. An extension must never UPDATE or DELETE a consent record outside the sweep. |
| Migration `v499_add_data_subject_request_and_export`: tables `data_subject_request` (trigger `trg_data_subject_request_pseudonymise`) and `privacy_export` (`user_id` ON DELETE CASCADE). Downgrade refuses while any request is logged unless `OT_ALLOW_DSR_DOWNGRADE=1`. | Both are classified in `audit_protection.EXEMPT_TABLES`. |
| Erasure inventory `INVENTORY_VERSION` 1 -> 2: stores `pg.voiceprint_consent_record` (de-attributed, reason `consent_evidence`), `pg.data_subject_request` (de-attributed, `request_log`), `pg.privacy_export` (deleted). | A receipt with version 2 names three more stores. |
| New audit event type `privacy.preset.apply` (ids and keys only). The consent, restriction, notice, export, request and `speaker_profile.delete` events land with the lanes that write them. | SIEM rules matching `privacy.*` see new types. |
| `DELETE /api/speaker-profiles/profiles/{uuid}` answers **202** `{"purge_task_id"}` instead of 204 (lane L2); an avatar object that cannot be deleted is now a 503 with nothing changed (it was logged and ignored). New routes `POST /api/privacy/profiles/{uuid}/withdraw-consent` and `PUT /api/privacy/profiles/{uuid}/restriction`. | A client of the delete route must follow the purge task (`GET /api/privacy/purge/{id}` is the deletion report). |
| `PurgeScope` gains the `profile` kind (fields `profile_ids`, `profile_uuids`, `speaker_ids`) and `purge_reason` the values `withdrawal` and `profile_delete`. | An extension that builds a `PurgeScope` or reads a purge's audit `purge_scope` sees a new `kind`. Only the profile's own routes and the retention sweep create it. |
| New beat task `privacy.retention_sweep` (utility queue, daily 05:35, off by default: profile expiry, consent-record, export-archive and request-log retention). `audit.retention_sweep` also deletes the OpenSearch audit indices `audit-logs-YYYY.MM` past `AUDIT_LOG_RETENTION_DAYS`. | A deployment that routes tasks by name needs `privacy.retention_sweep` on its utility queue. An edition whose OpenSearch user may not delete indices sees the failure in the sweep result and log, nothing else. |
| New erasure store `s3.media.exports` (`exports/<user uuid>/` in the media bucket, user and org-member erasures) and `Captured.export_targets`. New audit events `privacy.consent.withdraw`, `privacy.profile.restrict`, `speaker_profile.delete`, and the opt-in `content.speaker_profile.view`. | The export archives of a user are removed by an erasure; SIEM rules see four new types. |
| `app.auth.audit_query.query_audit_logs` takes `cursor` (an opaque `search_after` token) in place of `offset` and returns `next_cursor`; the audit read endpoints take `cursor` and answer 422 to a malformed one. The audit sink writes `event_id` into each event and the audit mapping types it `keyword`. | A caller passing `offset=` fails; page by `next_cursor`. Legacy events without `event_id` can tie within one millisecond. |

## 3. Backend layout by domain: moved import paths

Every flat module under `app/services`, `app/api/endpoints` and `app/tasks` moved into a domain
package, and so did the domain modules that sat in `app/core`, `app/utils`, `app/auth` and
`app/transcription` (that package is gone). Names, signatures, task names, queues, routes and schedule keys are unchanged; only the
import path of a module changed, and no alias is left at the old path. The documented extension
surface (`backend/tests/fixtures/extension_surface.txt`) moved as follows; an extension that
imports any other core module by path finds its new home in
`docs/design/repo-hardening/inventory/move-map.backend.tsv` and `move-map.tasks.tsv`.

| Old path | New path |
|---|---|
| `app.services.request_context.RequestContext` | `app.services.access.request_context.RequestContext` <!-- move-map: keep --> |
| `app.services.usage_service.record_event` | `app.services.llm.usage_service.record_event` <!-- move-map: keep --> |
| `app.services.collection_visibility.visible_collection_ids` | `app.services.media_collections.collection_visibility.visible_collection_ids` <!-- move-map: keep --> |
| `app.core.tenant_limits.TenantUploadLimits` | `app.services.organizations.tenant_limits.TenantUploadLimits` <!-- move-map: keep --> |
| `app.core.tenant_limits.RedactionFloor` | `app.services.organizations.tenant_limits.RedactionFloor` <!-- move-map: keep --> |
| `app.core.tenant_limits.set_retention_resolver` | `app.services.organizations.tenant_limits.set_retention_resolver` <!-- move-map: keep --> |
| `app.core.tenant_limits.set_upload_limits_resolver` | `app.services.organizations.tenant_limits.set_upload_limits_resolver` <!-- move-map: keep --> |
| `app.core.tenant_limits.set_chat_limits_resolver` | `app.services.organizations.tenant_limits.set_chat_limits_resolver` <!-- move-map: keep --> |
| `app.core.tenant_limits.set_allowed_models_resolver` | `app.services.organizations.tenant_limits.set_allowed_models_resolver` <!-- move-map: keep --> |
| `app.core.tenant_limits.set_redaction_floor_resolver` | `app.services.organizations.tenant_limits.set_redaction_floor_resolver` <!-- move-map: keep --> |
| `app.core.tenant_limits.resolve_redaction_floor` | `app.services.organizations.tenant_limits.resolve_redaction_floor` <!-- move-map: keep --> |
