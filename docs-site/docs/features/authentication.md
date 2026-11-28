---
title: Authentication & Security
---

# Authentication & Security

The deployment decides where identity lives, and the product enforces that decision everywhere.
Six identity sources can run at the same time, all configured from one admin surface
(Settings, Authentication), stored encrypted in the database and changeable without a restart.

This page is the tour. Concepts, settings and the full reference are in the
[Authentication overview](../authentication/overview.md); setup guides are linked below.

## Identity sources

| Source | What it is for | Guide |
|---|---|---|
| Local passwords | Self-registration, admin invitation or admin creation, with a password policy | [Overview](../authentication/overview.md) |
| LDAP / Active Directory | Auto-provisioning, group-based admission, and a periodic sweep that deprovisions removed accounts | [LDAP](../authentication/ldap.md) |
| OpenID Connect | Any conforming provider, authorization code flow with PKCE | [OIDC](../authentication/oidc.md) |
| SAML 2.0 | Identity providers that only speak SAML | [SAML](../authentication/saml.md) |
| PKI / X.509 | Mutual TLS at the reverse proxy, CAC/PIV, OCSP and CRL checks | [PKI](../authentication/pki.md) |
| Trusted header | A reverse proxy that already authenticates the user | [Proxy](../authentication/proxy.md) |

Directory groups map onto in-app groups and an optional role grant capped at `admin`; see
[IdP group mapping](../authentication/groups.md).

## Roles

Anything that changes how the deployment runs, or stores infrastructure credentials, needs
`super_admin`. Anything that manages users and their content needs `admin`. External identity
providers grant at most `admin`: `super_admin` is local-only, so it stays available when the
identity provider fails. The last `super_admin` cannot be demoted or deleted. The tier table is
in [Privilege tiers](../authentication/overview.md#privilege-tiers).

## What the server enforces

- **MFA** (TOTP with backup codes) is enforced at the server, not only in the interface: an
  unenrolled user gets a token that authorizes only the two setup endpoints.
- **Sessions** are refresh-token rows, rotated on every use, with idle and absolute timeouts and an
  optional concurrent-session limit. Changing a credential or a privilege revokes sessions.
- **Account lifecycle** is checked on every authenticated request: pending approval, expiry, an
  unacknowledged login banner and a forced password change each refuse the request with a
  machine-readable `detail.code`.
- **Lockout and rate limiting** apply to password logins and the authentication routes.
- **Secrets never leave the API.** Sensitive values come back as unset or set, never as text, and
  are stored encrypted (AES-256-GCM, keys derived with HKDF-SHA256).
- **Audit.** Every configuration change records the account that made it, under Settings,
  Authentication, Change history.

## Compliance posture

OpenTranscribe implements controls aligned with FedRAMP and NIST 800-53 families (IA-2, IA-5, AC-2,
AC-7, AC-8, AC-10, AC-12, AU-2, SC-12, SC-13, SC-28). This is a statement about implemented
controls, not a certification. FIPS 140-3 mode (`FIPS_MODE=true`) selects PBKDF2-SHA256 password
hashing, AES-256-GCM encryption, HMAC-SHA512 JWTs and SHA-512 token hashing; see the
[FIPS 140-3 compliance notes](https://github.com/attevon-llc/OpenTranscribe/blob/master/docs/FIPS_140_3_COMPLIANCE.md).

## Next steps

- [Authentication overview](../authentication/overview.md)
- [Email delivery](../authentication/email-delivery.md) for password resets and invitations
- [Admin panel](../user-guide/admin-panel.md)
- [Environment variables](../configuration/environment-variables.md)
