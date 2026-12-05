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
