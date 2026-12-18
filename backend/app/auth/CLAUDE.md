# app/auth — hybrid authentication (local · LDAP · OIDC · SAML · PKI · proxy)

## Purpose

Multiple auth methods run **simultaneously**, selected per-user by `User.auth_type`
(`local`, `ldap`, `oidc`, `pki`, `proxy`, `saml`: `core/auth_types.py:VALID_AUTH_TYPES`, enforced by a
DB CHECK, `v377`, value set swapped by `v380`, widened by `v383`). The set the CHECK admits has ONE
home, `core/auth_types.py:DB_ADMITTED_AUTH_TYPES` (`auth/constants.py` only re-exports it for the
cloud seam); the model CHECK bodies are rendered from it and
`tests/unit/auth/test_auth_type_allowlist_single_source.py` pins the newest migration to it. Configure in
Admin UI (Settings → Authentication): **DB `auth_config` wins over `.env`, which wins over the coded
default** (`auth_config_service.py`, `auth_settings.py`, `process_auth_settings.py`). Endpoints live in `api/endpoints/auth/` plus
`auth_config.py`, not here.

> There is **no `AUTH_TYPE` setting** (older docs mention it; nothing ever read it). Availability is
> per method: `local_enabled` / `ldap_enabled` / `oidc_enabled` / `pki_enabled` / `proxy_enabled` /
> `saml_enabled`.

## Identity source and account linking (issue #354)

`local_enabled` (never applies to an active `super_admin`), `allow_registration` (cannot be true
while `local_enabled` is false), per-user `auth_type` + `allow_local_fallback` (pki/oidc only) and
`pki_allow_password_fallback` (a ceiling). The super_admin exemption is load-bearing: auth config is
super_admin-gated, so without it a misconfigured IdP locks everyone out. `account_linking.py` is the
single "may an external identity take over an account?" rule (LDAP, PKI, OIDC, SAML; do not add a
fifth); its two refusals (email-match, provider-ID) never self-heal and need an audited super_admin
remedy. Full rules, gated routes and the `auth_type == local` traps (#867, #910, #912, #997):
`backend/app/auth/notes/identity-and-linking.md`.

## Pointers to sub-rules

- Admission control (group allow/block lists, `v381`): `backend/app/auth/notes/admission-control.md`.
- Trusted-header auth (`auth_type='proxy'`): header read at sign-in only; per-request consistency
  revokes on mismatch; absent groups header is not empty groups. `backend/app/auth/proxy/CLAUDE.md`.
- SCIM 2.0 (`/scim/v2`): no call writes a role or touches a `super_admin`; deliberately not rate
  limited. `backend/app/api/endpoints/scim/CLAUDE.md`. Service tokens (#1393, closed by default):
  `backend/app/auth/notes/service-tokens.md`.
- OIDC: `KEYCLOAK_*` env vars keep working (translated onto `oidc_*`); only the ID token
  authenticates; `user.oidc_subject` is unique only per issuer. `backend/app/auth/oidc/CLAUDE.md`.
- Registry providers vs the `auth_type` CHECK (#866): `backend/app/auth/notes/auth-type-checks.md`.
- Sessions, revocation, audit conventions: `backend/app/auth/notes/sessions-and-audit.md`.
- Gotchas (cookies, token `type`, banner, PKI, test IdPs): `backend/app/auth/notes/gotchas.md`.

## Privilege tiers

`role` ∈ {`user`, `admin`, `super_admin`}.

> **Anything that changes how the deployment runs, or that stores infrastructure credentials, is
> `super_admin`. Anything that manages users and their content is `admin`.**

| Tier | Dependency | Covers |
|---|---|---|
| user | `get_current_active_user` | own content, own settings, own MFA |
| admin | `get_current_admin_user` | user accounts, tasks, search/speaker maintenance |
| super_admin | `get_current_active_superuser` | auth config, role changes, audit log, ASR/engine settings, backups, media mirror, watch sources, redaction policy |

- In multi-tenant mode admin/super_admin reach tenant content only through a support-access grant
  (`services/access/platform_bypass.py`, `api/endpoints/access/support_access.py`; #1122). A grant
  never confers `org:admin`; every `/org-admin/*` route resolves the base context, which ignores the
  grant header.
- **Every platform-role path is a row in `docs/security/platform-access-matrix.tsv`** (#1281).
  Adding a route behind an admin dependency, a `.allows(` call, a `sees_all_in_scope` read or
  anything that builds a bypass fails `tests/unit/auth/test_platform_access_matrix.py` until you run
  `scripts/build/generate-platform-access-matrix.py --write`, read the diff and classify a
  platform-op route in `PLATFORM_OP_RULES` with a reason. A platform route returning another
  tenant's filenames must call `audit_metadata_access`; one acting on a row takes `ctx.bypass`.
- **One definition each**: the super-admin gate is `get_current_active_superuser` in
  `api/endpoints/auth/dependencies.py`, imported under that name everywhere (no aliases).
- `tests/unit/auth/test_route_privilege_tiers.py` walks the live dependency tree and fails on a route at
  the wrong tier or accidentally public. Add genuinely-public routes to `KNOWN_PUBLIC` **with a
  reason**.
- Creating more super_admins is a UI action (Settings → Users role select;
  `PUT /api/admin/users/{uuid}/role`, audited). Demoting or deleting the last super_admin is refused.

## Key files

- `oidc/`: protocol stages `config.py`, `discovery.py`, `endpoints.py`, `flow.py` (PKCE, token
  exchange, logout), `claims.py` (ID-token verification), `provisioning.py` (JIT), `admission.py`.
- `saml/`: SAML 2.0 SP (#35): `config.py`, `sp.py` (python3-saml bridge; **signature verification is
  python3-saml's, never hand-rolled**), `assertion.py`, `admission.py` (reuses
  `oidc.admission.check_group_admission`), `provisioning.py`. Endpoints in
  `api/endpoints/auth/saml.py`. Narrower than OIDC by design (no group-mapping table, no
  per-session logout tracking).
- `header_trust.py`: trusted-peer allowlist, immediate-peer resolver, fail-closed refusal and
  constant-time secret compare. **Two callers: `proxy/` and `pki_auth`.** Do not add a third.
- `proxy/`: `config.py`, `assertion.py` (trust, secret, admission, role cap), `provisioning.py`.
- `approval.py`: `approval_status` state machine and `initial_approval_status`, the one function
  every account-creation path asks "does this start pending?".
- `roles.py`: the authorization contract (about 35 lines; read first).
- `token_service.py`: JWT issue/verify, revocation (`revoke_token`,
  `revoke_all_user_tokens_in_transaction`, Redis JTI list, user epoch); mixes in `refresh_tokens.py`
  (create/verify/`rotate_refresh_token`, `_session_within_lifetime`). Also `session_ceiling.py`,
  `revocation_error.py`, and `refresh_token_queries.py` (every `refresh_token` statement; plan-tested).
- `mfa.py` (`MFAService`) · `lockout.py` (progressive, per identifier; `lockout_store.py`,
  `lockout_admin.py`) · `rate_limit.py` (slowapi, per-IP, trusted-proxy parsing) · `session.py`
  (`OIDCStateStore`, `InMemoryStore`, `get_redis_client`: **OIDC login state only, not sessions**) ·
  `audit.py` (`AuditLogger`) · `audit_sink.py` · `audit_events.py` · `audit_query.py` · `audit_export.py`.
- `direct_auth.py`, `external_sync.py`, `external_session.py`, `cookies.py`, `password_policy.py`,
  `password_aging.py`, `user_create.py` (`UserCreate` with the policy applied;
  `schemas.user.UserCreateBase` has none), `password_history.py`, `token_verify.py`,
  `password_reset.py`, `local_login.py` (`authenticate_user`, ORM password path; `core/security.py`
  may not import `app.auth`), and the SQL modules `identity_email_queries.py`,
  `account_queries.py`, `password_history_queries.py`.
- `provider_registry.py`: **cloud-edition seam**, empty in community. `constants.py` carries
  `CLOUD_SEAM_VERSION`; bump it on any seam signature change. Import paths an extension may rely on
  are in `tests/fixtures/extension_surface.txt`, enforced by
  `tests/unit/auth/test_extension_import_surface.py`: moving one needs a bump, a `moved` line and a row in
  the release's `docs/design/v<release>_downstream_changes.md`.

## Rules

- **`User.role` is the SOLE authorization truth.** `is_superuser` is a derived mirror of
  `role == super_admin` (CHECK `ck_user_superuser_matches_role`, `v369`). Never write it
  independently: use `roles.role_implies_superuser()`. External IdPs may grant at most `admin`;
  `super_admin` is local-only.
- **A session IS a `refresh_token` row**; refresh tokens rotate on every use and a replayed spent
  token revokes the family. Idle timeout is checked at refresh, not per request.
- **Every token carries a `type` claim and every consumer verifies it.** Never widen
  `get_current_user` to accept another type (the MFA half-token would become a full session).
- **Changing a credential or privilege must revoke sessions**: go through
  `services/accounts/account_security_service.py`. Access tokens die via the per-user epoch.
- `user_id` in an audit event is the ACTOR; the subject goes in `target_user_id` (access-control
  invariant, enforced by `tests/unit/auth/test_audit_actor_target.py`). Auth events never write directly
  from a request: they go through the audit outbox.
- **Secrets never leave the auth-config API** (`config_value` is `None`, `is_set` carries the signal;
  never return a placeholder).
- `get_optional_current_user` must stay in step with `get_current_user` on revocation and every
  lifecycle gate (`tests/unit/auth/test_optional_auth_lifecycle_gates.py`).
- **Negative login tests MUST use a nonexistent account**, never a wrong password for
  `admin@example.com` (progressive lockout poisons the suite).

## How it connects

- Frontend auth is **httpOnly-cookie based; there is no JS-readable token.** In-page calls use
  `fetch(..., {credentials: 'same-origin'})`.
- `GET /api/auth/session` is the SPA's session probe: **200 for anonymous, never 401** (a 401 caused
  a spurious logout cascade). It returns `refreshable` when only a refresh cookie is present.
- Setup docs: `docs-site/docs/authentication/{overview,ldap,oidc,saml,pki,proxy,groups}.md`.
- DB models: `UserMFA`, `PasswordHistory`, `RefreshToken` (`app/models/`).
