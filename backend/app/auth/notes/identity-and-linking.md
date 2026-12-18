# Identity source and account linking

Detail moved out of `backend/app/auth/CLAUDE.md`.

## The identity-source model (issue #354)

Three settings answer "our IdP owns identity, why can users still get in with a password or
self-register?":

| Setting | Meaning | Safety rule |
|---|---|---|
| `local_enabled` | may accounts holding a local password authenticate at all | **never applies to an active `super_admin`** |
| `allow_registration` | may anyone create their own account | cannot be true while `local_enabled` is false |
| per-user `auth_type` + `allow_local_fallback` | which method authenticates this account | `allow_local_fallback` is pki/oidc-only, super_admin-settable |
| `pki_allow_password_fallback` | deployment ceiling over the per-user flag for pki accounts | effective = per-user AND this; defaults `True` so it adds no restriction on upgrade |

- `local_enabled` does not hide the username/password form: LDAP authenticates through the same
  form. The login page renders it on `local_enabled || ldap_enabled`.
- With `local_enabled` off, the anonymous local-account routes are gated
  (`api/endpoints/auth/local_auth_gate.py`, issue #997): `verify-email` and
  `verify-email/resend` 404, `register` 403s even if the env fallback says open, and
  `password-reset/request` / `confirm` serve only the active `super_admin` break-glass account.
  Anyone else gets the usual generic answer with no reset work and no audit write. The service
  (`auth/password_reset.py`) is still ungated: it checks `auth_type == 'local'` and `is_active`,
  never `local_enabled`. The break-glass chain completing is the point: an operator who disabled
  local auth while the IdP was misconfigured, and lost the break-glass password, has no other way
  back into the super_admin-gated auth config (issue #910; pinned by
  `tests/unit/auth/test_identity_source_policy.py` and over HTTP by
  `tests/api/test_local_auth_disabled_surface.py`). `/token` and the invitation routes are NOT
  gated: LDAP signs in through `/token`, and invitations also provision external-IdP accounts.
- The super_admin exemption is load-bearing: auth configuration is super_admin-gated. Enforced in
  `api/endpoints/auth/authenticators.py:_local_auth_permitted`.
- `allow_registration` is read by `api/endpoints/auth/registration.py` through
  `get_auth_settings(db)`. It once read `settings.ALLOW_OPEN_REGISTRATION` directly while the admin
  UI wrote the DB key, and the env var was missing from `ENV_TO_CONFIG_MAPPING`, so the toggle did
  nothing.

## `account_linking.py`: one rule for "may an external identity take over an account?"

Used by LDAP, PKI, OIDC and SAML. Do not add a fifth. SAML always passes `email_verified=False`
(`saml/assertion.py:SAML_ASSERTS_EMAIL_VERIFIED`, matching PKI/LDAP): SAML has no standard
"verified address" assertion, so an email-match link is refused unconditionally rather than being
an admin-togglable setting.

**Two refusals, two remedies, and neither self-heals, by design** (issue #867). The provider-ID
branch refuses when the source's asserted email no longer matches the stored one, and that check
runs before every provider's profile-refresh code, so an ordinary IdP-side rename is a permanent
lockout until an administrator acts:

| Refusal | What is wrong | Remedy (both super_admin, audited, both refuse a `super_admin` target) |
|---|---|---|
| email-match | the account carries no provider identifier | `PUT /api/admin/users/{uuid}/link-identity` |
| provider-ID | the identifier matches, the stored email is stale | `PUT /api/admin/users/{uuid}/external-email` |

Both are reachable from the "Link an external identity" modal in Settings, Users.

- The email remedy refuses an account carrying no external identifier: it fixes a linked
  identity and is not a general "rewrite anyone's login email" power (for a `local` account the
  email is the credential identity).
- The comparison is `account_linking.emails_agree` (case- and whitespace-insensitive, the same
  rule `dependencies._enforce_proxy_identity_consistency` applies). It was byte-exact once, so an
  IdP that re-cased an address locked the account out.
- ⚠️ Both remedies refuse or convert an `auth_type == local` target (issue #912). `link-identity`
  used to set the provider column without touching `auth_type`, leaving a `local` account carrying
  an `ldap_uid`/`oidc_subject`/`pki_subject_dn`. It now converts `auth_type` to the linked
  provider (and revokes sessions) whenever the account is exactly `local`; an already-external
  `auth_type` is left untouched, so it is a one-way door out of `local`, never a demotion between
  external methods. `external-email` refuses a `local` target outright, even one carrying an
  identifier column (a legitimate SCIM-provisioned state: `scim_service.create_user` stamps
  `external_id` onto a `local` row without guessing an `auth_type`). The check is plain equality
  against `AUTH_TYPE_LOCAL`, never a membership test against the valid-auth-type set (issue #866).

## SAML scope

`saml/` is deliberately narrower than OIDC provisioning: it does not extend
`services/auth/idp_group_mapping_service.py`'s `group_mapping` table (its `source` column is
CHECK-constrained to a closed set; widening it is a separate schema change) and does not track
`(NameID, SessionIndex)` per session, so SP-initiated logout ends only the local session. Both are
documented follow-up scope. `POST /saml/acs` and `GET|POST /saml/sls` are the IdP's own targets,
so unlike OIDC's callback they finish with an HTTP redirect plus cookies, not JSON.
