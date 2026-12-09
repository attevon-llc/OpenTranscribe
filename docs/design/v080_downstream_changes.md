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
| Coming in the same release (lanes L2-L4): a `profile` layer in the voiceprint policy (`locked_by: "profile"`), and `DELETE /api/speaker-profiles/profiles/{uuid}` answering **202** `{purge_task_id}` instead of 204. | A client of the delete route must follow the purge task. |
