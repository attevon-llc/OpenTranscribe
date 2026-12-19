---
sidebar_label: OpenID Connect (OIDC)
---

# OpenID Connect (OIDC)

OpenTranscribe authenticates against **any conforming OpenID Connect provider** — Keycloak,
Authentik, Authelia, Okta, Entra ID, Auth0, Zitadel, Google — with the authorization-code flow and PKCE.

Keys are `oidc_*`, the admin tab is **OIDC**, the backend routes are `/api/auth/oidc/login` and `/api/auth/oidc/callback`. The registered redirect URI is the SPA's `/login` page, never those routes. `KEYCLOAK_*` variables still work (the legacy spelling wins when both are set).

## How endpoints are resolved

With **Discovery URL** empty (the default, for Keycloak) endpoints come from the realm template
`<server>/realms/<realm>/protocol/openid-connect/{auth,token,userinfo,logout,certs}`. With it set,
they come from the provider's `.well-known/openid-configuration` (use this for everyone else).

**When a discovery URL is set, `oidc_realm` is ignored.** The discovery document and JWKS are
cached in-process for 15 minutes; if discovery cannot be fetched the backend logs a warning and
falls back to the realm URLs, and an incomplete response is not cached.

**Internal URL still applies.** Back-channel calls (token exchange, JWKS, userinfo, logout) go to
the internal host; the authorization URL the *browser* follows stays on the public server URL.
The discovery URL is checked against SSRF with private addresses **allowed**, since an IdP on the
LAN or compose network is the normal case.

## Token validation

**Only the ID token authenticates**; a missing or invalid one is a hard 401, there is no fallback to
the access token, and `openid` is always added to the requested scopes. The access token is used
only as a bearer credential against `userinfo`, when the roles claim is absent from the ID token.

`oidc_verify_audience` and `oidc_verify_issuer` default **on** (audience is compared with
`oidc_audience`, else `oidc_client_id`; issuer with the discovery document's `issuer`, else
`oidc_issuer`); `oidc_use_pkce` defaults on. An unparseable stored value falls back to the declared
default, never `false`.

## Configuration reference

![/settings > Authentication > OIDC: Filled panel with discovered claims](/img/screenshots/auth/auth-oidc.png)

Settings → Authentication → **OIDC** (super_admin). Each field is an `oidc_*` key with an
`OIDC_*` environment spelling (`oidc_server_url` is `OIDC_SERVER_URL`); the historical `KEYCLOAK_*`
names still work. The keys: `enabled`, `server_url`, `internal_url`, `discovery_url`, `realm`
(ignored when Discovery URL is set), `client_id`, `client_secret` (sensitive), `callback_url`,
`admin_role`, `roles_claim`, `issuer`, `scopes`, `timeout`, `verify_audience`, `audience`,
`use_pkce`, `verify_issuer`. The full list with defaults is in
[Environment variables](../configuration/environment-variables).

Defaults: `oidc_realm=opentranscribe`, `oidc_admin_role=admin`,
`oidc_roles_claim=realm_access.roles`, `oidc_scopes=openid email profile`, `oidc_timeout=30`.

**The Callback URL is the frontend login page**, e.g. `https://yourdomain.com/login`, not a
backend API path. Pointing it at the backend is the cause of "the browser shows raw JSON
instead of logging in".

## Per-provider settings

A **Provider preset** dropdown (Keycloak, Authentik, Entra ID, Okta, Google Workspace, Generic)
fills the roles claim, scopes and discovery URL, and shows that provider's known caveat. Use it:
a wrong claim path lets login succeed while roles come back empty.

**Roles Claim** is the dotted path to the group or role names. The default `realm_access.roles`
is Keycloak-specific; left unchanged elsewhere, nobody matches the admin role.

| Provider | Discovery URL | Roles Claim |
|---|---|---|
| Keycloak | *(leave empty — realm URLs are used)* | `realm_access.roles` |
| Authentik | `https://auth.example.com/application/o/<slug>/.well-known/openid-configuration` | `groups` |
| Okta | `https://<org>.okta.com/.well-known/openid-configuration` | `groups` |
| Entra ID | `https://login.microsoftonline.com/<tenant>/v2.0/.well-known/openid-configuration` | `roles` |
| Authelia | `https://auth.example.com/.well-known/openid-configuration` | `groups` |

Authentik and Okta issue groups only when the `groups` scope is requested: add it to the
provider **and** to **Scopes**.

## Local test providers

`./opentr.sh start dev --with-keycloak-test` (Keycloak at `http://localhost:8180`) and
`--with-authentik-test` (Authentik at `http://localhost:9022`) start throwaway providers; the
overlays are in [Testing](../developer-guide/testing). Register `http://localhost:5173/login`
as the redirect URI; Server URL must be browser-reachable, Internal URL is the compose service name
(`http://keycloak:8080`).

## Provider-specific gotchas

These are the ones that produce support tickets. None of them is a bug in
OpenTranscribe; all of them look like one.

**Any provider**: register the **frontend** `/login` route as the redirect URI (the
`/api/auth/oidc/*` routes are internal), and keep `openid` in the scopes.

**Keycloak**: realm roles are **not in the ID token by default**; enable "Add to ID token" on the
`roles` client-scope mappers. The default Audience Resolve mapper emits `aud: account`, not your
client id. Read `issuer` from discovery (the `/auth` prefix went away in Keycloak 17).

**Authentik**: discovery is per application. The signing algorithm follows the key type (RSA gives
RS256, EC P-256 gives ES256); with no signing key it signs HS256 with an empty JWKS, so always
select one. Groups arrive in a flat `groups` claim (`oidc_roles_claim=groups`).
`email_verified` is hardcoded `false` (see [account linking](#account-linking)).

**Okta**: the org and a custom authorization server have different issuer strings, and a mismatch
fails `iss` validation. Groups need a Groups claim on the server **and** the `groups` scope.

**Microsoft Entra ID**: multitenant metadata returns the placeholder
`https://login.microsoftonline.com/{tenantid}/v2.0` as issuer, so use a tenant-specific discovery
URL. App roles arrive in `roles`; `groups` holds GUIDs unless `optionalClaims` asks for names, and
above 200 groups the claim is **omitted** (replaced by `_claim_names`), so the most privileged
users can look group-less. `email_verified` is not emitted.

**Google**: no groups claim and no `end_session_endpoint`. Two issuer spellings are valid
(`https://accounts.google.com`, `accounts.google.com`). A refresh token comes only on the first
code exchange; recover with `prompt=consent`.

## Government / FedRAMP: Keycloak as X.509 PKI Broker

Keycloak can validate CAC/PIV certificates via mTLS at the edge and inject certificate metadata
into the OIDC token as claims, which OpenTranscribe uses to fill the user record and enforce
PKI-based admin access.

### How it works

Browser/CAC reader to Keycloak (mTLS), which injects certificate claims into the token.
OpenTranscribe stores them on the user record and grants admin if the cert DN is in
`PKI_ADMIN_DNS` **or** the realm role matches `OIDC_ADMIN_ROLE`.

### Keycloak X.509 Authenticator Setup

Copy the **browser** flow, add **X509/Validate Username Form** as **ALTERNATIVE** (password
fallback stays), set **User Identity Source** to Subject's Common Name, leave canonical DN off,
choose OCSP or CRL revocation checking, and bind the flow under **Authentication → Bindings**.

### Certificate claim names

Keycloak may use short names or the `x509_cert_*` prefix; both work. Add a **Protocol Mapper**
to your client to put them in the access token. Stored on the user: `cert_dn` as
`pki_subject_dn`, `cert_serial` as `pki_serial_number`, `cert_issuer` as `pki_issuer_dn`,
`cert_org` as `pki_organization`, `cert_ou` as `pki_organizational_unit`, `cert_valid_from` (alias
`x509_cert_not_before`) as `pki_not_before`, `cert_valid_until` (`x509_cert_not_after`) as
`pki_not_after`, `cert_fingerprint` (`x509_cert_sha256_fingerprint`) as `pki_fingerprint_sha256`.

### Government DN format

`CN=Doe John jdoe,OU=Agency,...` is parsed automatically: display name `John Doe`; the email
username token (`jdoe`) is used for account lookup only.

### PKI-based admin access

A certificate DN in `PKI_ADMIN_DNS` grants admin regardless of the realm role. Separate multiple
DNs with semicolons (commas are part of DN syntax):
`PKI_ADMIN_DNS=CN=Doe John jdoe,OU=Agency,O=U.S. Government,C=US;CN=Smith Jane jsmith,...`.

Environment variables for this path: `PKI_ADMIN_DNS`, `OIDC_ADMIN_ROLE`, `OIDC_VERIFY_ISSUER` and
`OIDC_VERIFY_AUDIENCE` (both default `true`).

## Admission control

Without it, **every identity in the realm gets an account** on first login; `oidc_admin_role`
*elevates*, it does not admit. Set `oidc_allowed_groups` (`OIDC_ALLOWED_GROUPS`; empty admits
everyone) and `oidc_blocked_groups` (evaluated first; refuses outright), both semicolon-delimited
because directory-brokered values contain commas. The check runs on every login, so removing
someone from the group locks them out. The full model, with `require_account_approval`, is in
[Admission control](./overview#admission-control).

## Provisioning, roles and groups

Created on first login (`auth_type='oidc'`, `oidc_subject` = the token's `sub`).

- **`oidc_admin_role`**: a caller carrying that value in the roles claim becomes `admin`.
- **Group mappings** ([IdP group mapping](./groups)) map claim values to groups and/or a role on
  every login, OR-ed with the above. An identity provider can grant at most `admin`;
  `super_admin` is local-only. There is no periodic OIDC sweep, unlike LDAP.

### Account linking

An OIDC login takes over an existing account with the same email only when the provider asserts
`email_verified: true`, and never a `super_admin`. **Authentik hardcodes `email_verified` to
`false`; Entra ID omits it**, so on those providers link the identity deliberately from the admin
UI. A refusal is audited as `ACCOUNT_LINK_REFUSED`. See [Account linking](./overview#account-linking) and [IdP group mapping](./groups).

## Sessions and logout

The provider's **ID token is stored encrypted on the session row** (`refresh_token.oidc_id_token`),
never in a cookie, because RP-Initiated Logout needs it as `id_token_hint`. Rotation, revocation
and the concurrent-session cap delete it. Logout attempts a back-channel logout at the provider's
`end_session_endpoint`; a provider without one (Google) only clears the local session, and a failed
federated logout is reported, not shown as clean.

## MFA

Configure MFA at the IdP; local MFA is bypassed only for provider sign-ins. See [MFA](./mfa).

## Troubleshooting

- **"OIDC authentication is not enabled"**: Database configuration wins, so `enabled=false` there overrides `true` in `.env`.
- **Provider 404s at `/realms/<x>/protocol/openid-connect/auth`**: that is the realm URL shape. Set **Discovery URL**; if it persists, discovery failed (log: `OIDC discovery failed for …`), so check the backend container can reach it.
- **Nobody gets admin**: **Roles Claim** is still `realm_access.roles`, **Admin Role** differs in case, or the group scope is missing from the provider or **Scopes**. **Test Connection** reports whether the Roles Claim path is in the provider's `claims_supported`.
- **"Invalid access token" for a user with a local account**: the email-match link was refused; see [Account linking](#account-linking).
- **"Invalid or expired state parameter"** (10-minute state tokens): retry, clear cookies. **"Failed to exchange authorization code"**: check the client secret and exact callback URL.
- **Raw JSON in the browser**: the callback URL points at the backend; use `https://your-domain/login`.
