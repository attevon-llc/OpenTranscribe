---
title: Authentication, audit and quarantine settings
description: Super admin settings for sign-in sources, SCIM, MFA, the audit log and quarantine
---

These sections of the [Admin Panel](./admin-panel.md) configure how people sign in and record what happens. Most are **super admin** only.

## Authentication Configuration

![/settings > Authentication: Tab list](/img/screenshots/auth/auth-settings-tabs.png)
![/settings > Authentication > Service tokens: Token list with status chips](/img/screenshots/auth/auth-service-tokens.png)

**Super Admin only.** The **Authentication** section (re-run the first-run wizard from its header) configures every identity source at
runtime, without restarting services. Precedence is **database → environment variable → coded
default**, so once you save a panel the stored value wins.

### Tabs

| Tab | Purpose |
|-----|---------|
| **Local Auth** | Local password login, self-registration, password policy, MFA enforcement, account lockout, login banner |
| **LDAP/AD** | Directory connection, search base, bind credentials, attribute mapping, admission and admin groups |
| **OIDC** | Any OpenID Connect provider — discovery URL, client ID/secret, callback, roles claim, token-validation controls |
| **PKI/Certificate** | X.509 settings, CA path, trusted proxies, mode, revocation checking |
| **Trusted Header** | Identity asserted by a trusted reverse proxy (see [Trusted-header (proxy)](../authentication/proxy)) |
| **SAML 2.0** | SAML 2.0 service provider — IdP metadata/entity ID, ACS/SLS endpoint settings, attribute mapping, admission groups (same group-list syntax as OIDC) |
| **Group mappings** | Bind LDAP/OIDC group claims to an in-app group and/or a role grant, with a dry-run tester ([IdP group mapping](../authentication/groups)) |
| **SCIM provisioning** | Bearer tokens for SCIM 2.0 provisioning from an IdP — create, view status, and revoke (see [SCIM Provisioning](../authentication/scim.md#create-and-rotate-a-token)) |
| **Directory sync** | Periodic reconciliation of LDAP-backed accounts against the directory: disables accounts the directory no longer reports and re-applies group mappings (off by default; has a dry-run mode and a cap on disables per run) |
| **Sessions** | Token lifetimes, idle and absolute session timeouts, concurrent-session limit and policy |
| **Auth Email** | Which email configuration carries authentication mail (see [Auth email designation](#auth-email-designation)) |
| **Change history** | Who changed which auth setting, and when |

Each tab has **Save**, and LDAP and OIDC have **Test Connection** to verify before committing.

Two behaviours worth knowing:

- **Secrets are never sent back to the browser.** A sensitive field shows "configured — leave
  blank to keep it"; the API returns `null` plus an `is_set` flag rather than a placeholder.
- **A typo'd key is rejected.** Writes are validated against a per-category schema, and
  incoherent combinations (self-registration on with local login off) are refused with a message
  naming which switch to change first.

The **Change history** tab reads `auth_config_audit` in PostgreSQL and shows configuration changes with
the account that made each one. It is a different source from the **Audit Logs** section below,
which streams security events from OpenSearch and carries no configuration changes.

```mermaid
flowchart LR
    A[Super admin saves config] --> B[auth_config row updated + audited]
    B --> C[Next auth request reads new config]
    C --> D{Identity source}
    D -->|local| E[Password + policy + optional MFA]
    D -->|ldap| F[Directory bind + group mapping]
    D -->|oidc| G[Auth-code + PKCE, ID token verified]
    D -->|pki| H[Certificate via trusted proxy]
```

### Auth email designation

Password resets, invitations and email-verification links need a mail transport. The provider
rows themselves live in **Settings → Watch Sources → Email configurations**; one of them is
*designated* to carry authentication mail at **Settings → Authentication → Auth Email** (super
admin only). Clearing the designation falls back to the `SMTP_*` environment transport. When
neither exists, a warning appears on that tab, on the Invite form and in the first-run wizard
summary; see [Email delivery](../authentication/email-delivery.md). A designation naming a missing or disabled
configuration is rejected when you save it, and deleting or disabling the designated row is
refused while it holds the designation.

SCIM Provisioning: see [SCIM provisioning](../authentication/scim.md).

### Service tokens

Programs that call the API without a person signing in use a **service token** issued to a
**service account** (super_admin only). A service account cannot sign in, never becomes a
person, and shows in Settings → User Management, where it can be deactivated or deleted. Scopes, limits,
rotation, revocation and every error code are on
[Service tokens for API clients](../authentication/service-tokens.md).

Security Settings: see [Multi-factor authentication](../authentication/mfa.md).

Audit Log Viewer: see [Audit log](../compliance/audit-log.md).
