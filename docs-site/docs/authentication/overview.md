---
title: Authentication Overview
---

OpenTranscribe has six identity sources (local passwords, LDAP/AD, OIDC, SAML 2.0, PKI/X.509 and
trusted-header proxy) that run *simultaneously*; `user.auth_type` records which one owns each account.

Everything is configured in **Settings → Authentication** (tabs: Local Auth, LDAP/AD, OIDC,
PKI/Certificate, Trusted Header, SAML 2.0, Group mappings, SCIM provisioning, Directory sync,
Sessions, Auth Email, Change history), **super_admin-only**. Configuration lives in the `auth_config`
table, secrets are encrypted with AES-256-GCM, and changes apply without a restart.

{/*shot: auth-local-tab*/}
{/*shot: auth-sessions-tab*/}
{/*shot: auth-change-history*/}

## Where a setting comes from

Every auth setting resolves **database (`auth_config`) → environment variable → coded default**.
A saved panel wins; the variable is a bootstrap seed and fallback. Secrets never leave the API (a
sensitive key returns `config_value: null` plus `is_set`).

## Identity sources

Local password (`auth_type` `local`, this page), [LDAP / Active Directory](./ldap) (`ldap`),
[OpenID Connect](./oidc) (`oidc`: Keycloak, Authentik, Okta, Entra ID, Authelia, Auth0, Zitadel…),
[SAML 2.0](./saml) (`saml`), [PKI / X.509](./pki) (`pki`) and [trusted header](./proxy) (`proxy`).
Directory groups map onto in-app groups and a role: [IdP group mapping](./groups).

## The identity-source model

Why can people still use a password, or self-register, when the IdP owns identity?

| Setting | Where | Meaning |
|---|---|---|
| `local_enabled` | Authentication → Local Auth | May accounts holding a local password authenticate at all |
| `allow_registration` | Authentication → Local Auth | May anyone create their own account |
| `user.auth_type` | Settings → User Management | Which source owns *this* account |
| `user.allow_local_fallback` | Settings → User Management (super_admin only) | May *this* external account also use a local password |
| `pki_allow_password_fallback` | Authentication → PKI/Certificate | Deployment **ceiling** over the per-user flag, for `pki` accounts |

Rules the code enforces:

- **`allow_registration` cannot be true while `local_enabled` is false**: self-registered accounts
  are local, so they could never sign in. The API rejects it with a 400 naming the switch, and
  re-checks the *resulting* state so it cannot be assembled one save at a time.
- **`local_enabled` does not hide the username/password form**: LDAP uses it too, so the page shows
  it when `local_enabled` **or** `ldap_enabled` is on.
- **Local password fallback:** `local` always may; `ldap` never (no local password is stored);
  `pki` and `oidc` only with the per-user opt-in, and for `pki` only if the deployment ceiling also
  allows it. An unrecognised `auth_type` is refused.
- **With `local_enabled` off, password reset serves only the break-glass account.** Email
  verification and self-registration go off with local login; other accounts get the generic reset
  response. An active `super_admin` can still complete a reset, so a working mail transport matters.
  Invitations keep working, since they also provision external accounts.

### The super_admin exemption

**An active `super_admin` with a local password path is never blocked by the deployment's own
identity-source policy** (`local_enabled` and `pki_allow_password_fallback` do not apply). A local
path means `auth_type='local'`, or an external one with `allow_local_fallback` set. With that flag
the account is also **exempt from lockout** (NIST AC-7 permits it; attempts are still recorded).
This is load-bearing: without it a misconfigured IdP plus disabled local login would lock everyone
out of the screen that fixes it.

## Privilege tiers

`user.role` is the **sole** authorization truth (`is_superuser` mirrors `role == super_admin`, by a
database CHECK). Anything that changes how the deployment runs, or stores infrastructure
credentials, is `super_admin`; anything that manages users and their content is `admin`.

| Tier | Covers |
|---|---|
| `user` | Own content, own settings, own MFA |
| `admin` | User accounts, tasks, search and speaker maintenance, data integrity, retention |
| `super_admin` | Authentication config, role changes, audit log, ASR provider, engine settings, backups, media mirror, watch sources, redaction policy |

- **super_admins are made in the UI** (User Management → Role, audited `PUT /api/admin/users/{uuid}/role`);
  the last one cannot be demoted or deleted. **External providers grant at most `admin`**, enforced
  in the service, the schema and a database CHECK; `super_admin` is the local break-glass account.

## Admission control

**Admission** asks whether the deployment wants you; without it OIDC provisioning minted an account
for every identity in a corporate tenant.

Controls: `ldap_user_groups`, `oidc_allowed_groups` / `oidc_blocked_groups` and
`require_account_approval` (self-registration **and** every external JIT path). Empty or off means no restriction.

- **An empty allow-list admits everyone** (the other reading would lock out every existing
  deployment on upgrade). **Blocked means denied** and is evaluated first.
- OIDC lists are **semicolon-delimited** (DNs contain commas), matched case-insensitively against
  `oidc_roles_claim`, re-checked on **every** login; refusals are the generic 401, reason in the audit log.

### Approval queue

`require_account_approval` gives a new account `approval_status = pending` (distinct from
`is_active`); pending or rejected accounts get **403** `account_pending_approval` or
`account_rejected`. Admins clear it at `GET`/`POST /api/admin/user-approvals`. Turning the setting
off releases pending accounts; rejected stays rejected; the bootstrap super_admin is never pending.

## Account lifecycle

### Invitations

Settings → User Management → **Invite**: an address, `role` and `auth_type`; the recipient gets an
emailed link and chooses a credential (or goes to the IdP). Use it when self-registration is off. Tokens are SHA-256 hashed, single-use and expiring; every rejection returns the same message.

### Email verification

`require_email_verification` (Local Auth) gates **local password login only**; the provider asserts
the address for LDAP, OIDC, SAML, PKI and proxy accounts. Tokens expire after 24 hours, 3 issues per hour.

### Forced password change

`user.must_change_password` confines the account to `PUT /users/me` and logout; everything else
returns **403** `detail.code == "password_change_required"`. An admin reset sets it, as does a local
password older than `password_max_age_days`. A NULL `password_changed_at` is not forced (older
accounts were never stamped); the backend logs a warning instead.

### Account expiry

`user.account_expires_at` time-boxes an account; afterwards every request returns **403**
`account_expired` (no exempt route) and is audited.

### Login banner acknowledgment (FedRAMP AC-8)

With `login_banner_enabled` on, a user who has not acknowledged the banner gets **403**
`detail.code == "banner_acknowledgment_required"` on every route except the banner, the
acknowledgment endpoint and logout. An empty `login_banner_text` shows the standard U.S. Government
(DoD) consent notice in English. **Editing the text re-asks everyone** (compared with the config
row's `updated_at`).

### Sessions

A session is a `refresh_token` row; limits, rotation, revocation and timeouts all key off it.

Defaults: `jwt_access_token_expire_minutes` 60 and `jwt_refresh_token_expire_days` 7 (both require
a restart); `session_idle_timeout_minutes` 15; `session_absolute_timeout_minutes` 480;
`max_concurrent_sessions` 5 (0 = unlimited); `concurrent_session_policy` `terminate_oldest` or
`reject` (429; hitting the cap is audited).

- **Idle timeout is checked at refresh**, not per request (polling would reset the clock), so its
  granularity is one access-token lifetime. The absolute timeout is carried forward, never
  recomputed; NULL columns are valid and stamped on first rotation, so an upgrade signs nobody out.
- Users revoke sessions under **Settings → Profile & Security → Active sessions**; admins use
  `GET`/`DELETE /api/admin/users/{uuid}/sessions`.

#### Sessions held by an external identity provider

With no `refresh_token` row to age, the browser enforces the **idle timeout** (`GET /api/auth/methods`
publishes both limits; only real input counts; a warning two minutes before, then a lock screen and
provider sign-out). The **absolute timeout** counts from the provider's `auth_time`; the backend
refuses an older token with **401** `session_expired` (not enforced for a provider without `auth_time`;
`EXTERNAL_SESSION_ABSOLUTE_TIMEOUT_ENFORCED=false` turns it off). `0` via `.env` disables a limit.

### Directory-sync deprovisioning (LDAP)

A periodic sweep disables `auth_type='ldap'` accounts gone from the directory **and revokes their
sessions**: [LDAP → Directory sync](./ldap#directory-sync-and-deprovisioning).

## Account linking

Every external source resolves a user by its own identifier first (`ldap_uid`, `oidc_subject`,
`pki_subject_dn`) and only then by email, which is a takeover vector: whoever can write the address
at the source could inherit an existing account. One rule serves LDAP, OIDC, SAML, PKI and proxy:

1. Link on an email match **only when the source asserts the address is verified**.
2. **Never** link a `super_admin` by email.

A refusal **fails the login** (no second account) and is audited as `AUTH_LOGIN_FAILURE` with
`error_code ACCOUNT_LINK_REFUSED`; the caller sees the generic bad-credential failure, so it is no
probe for addresses. **Operator remedy:** set the account's provider identifier from the admin UI,
or change one of the two addresses.

Authentik hardcodes `email_verified` to `false` and Entra ID omits it, so on those providers an
OIDC login does not take over an existing local account: use the operator remedy above.

## Password policy, lockout, rate limiting

Password settings (`password_policy_enabled`, `password_policy_profile`, `password_*`) follow
[Password policy levels](../configuration/password-policy.md): `hardened` is the code default, and a
fresh install's `.env.example` sets `standard`. Defaults and bounds of the rest:
`account_lockout_enabled` true; `account_lockout_threshold` 5 (1–1000);
`account_lockout_duration_minutes` 15 (1–10080); `account_lockout_progressive` true;
`account_lockout_max_duration_minutes` 1440 (1–525600); `rate_limit_enabled` true;
`rate_limit_auth_per_minute` 10 (1–10000).

- Lockout is keyed on a canonical identifier per account (email and LDAP uid share one budget);
  rate limiting is per-IP through the trusted-proxy chain.
- **A database that cannot answer is a 503 with `Retry-After`, never a 401**, and records no
  lockout attempt. A wrong password with a healthy database is the usual counted 401.
- The dev overlay relaxes both (120 requests/min, lockout threshold 100); production never loads it.

## Email, audit and compliance

Password resets, invitations and verification links need a designated mail provider or `SMTP_*`
settings, or they are not sent ([Email delivery](./email-delivery.md)). Authentication and admin
events go to the OpenSearch-backed audit log (Settings → Audit Logs, super_admin; see
[Audit log](../compliance/audit-log)); **Authentication → Change history** shows who changed the auth
configuration, from `auth_config_audit` in Postgres. SCIM: [SCIM provisioning](./scim.md); MFA:
[Multi-factor authentication](./mfa.md). The FedRAMP and NIST control behind each feature is in
[Controls mapping](../compliance/controls-mapping); every variable is in
[Environment variables](../configuration/environment-variables.md).
