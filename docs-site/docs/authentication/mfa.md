---
title: "Multi-factor authentication"
description: "TOTP multi-factor authentication with backup codes: enabling it, requiring it, and how it is enforced."
---

![/settings > Profile and Security: Erase my account card](/img/screenshots/settings/settings-erase-my-account.png)

Part of [Authentication Overview](./overview.md).

OpenTranscribe supports time-based one-time passwords (TOTP, RFC 6238) with one-time backup
codes. Any authenticator app works: Google Authenticator, Microsoft Authenticator, Authy.

## Turn it on

A super admin enables it at **Authentication → Local Auth → Multi-Factor Authentication (MFA)**.
These settings live in the database and take effect without a restart.

| Setting | Default | Effect |
|---|---|---|
| `mfa_enabled` | `false` | Users can enrol (**Enable TOTP-based MFA**) |
| `mfa_required` | `false` | Every user must enrol (**Require MFA for all users**) |
| `mfa_required_for_admins` | `false` | Administrators must use MFA even when `mfa_required` is off; no effect while `mfa_enabled` is off (**Require MFA for administrators**) |
| `mfa_issuer_name` | `OpenTranscribe` | The name shown in the authenticator app |
| `mfa_backup_code_count` | 10 | Backup codes issued at enrolment |
| `mfa_token_expire_minutes` | 5 | Lifetime of the half-token between password and code |

## Enrol

Each user does this in the **Security** section of their settings:

1. Choose **Enable MFA** to show a QR code.
2. Scan it with a TOTP app.
3. Enter the 6-digit code to confirm.
4. Save the **backup codes**. They are shown once.

To disable MFA, a user gives a valid TOTP code or a backup code. A backup code is single-use,
and one used to disable MFA is consumed. An administrator can clear someone's enrolment so they
can enrol again from **Settings → User Management → Reset MFA**.

## How it is enforced

- **At the server, not only in the interface.** With `mfa_required` on, a user who has not
  enrolled receives a short-lived, enrolment-scoped half-token. It authorizes only `/mfa/setup`
  and `/mfa/verify-setup`; completing enrolment issues the session. An API client that ignores
  the hint gets no session.
- **Every token has a purpose, and every consumer checks it.** Access, refresh and MFA tokens
  share a signing key, so the `type` claim is the only thing that separates them. The MFA
  half-token can never act as a full session.
- **Codes are single-use.** A TOTP code cannot be replayed inside its step window, and the
  half-token's identifier is blacklisted once verified. One step of clock drift either side is
  accepted (`TOTP_VALID_WINDOW`, default 1).
- **Backup codes are stored hashed** (bcrypt, or PBKDF2-SHA256 when [FIPS mode](../operations/fips-mode.md)
  is on). The TOTP hash algorithm is `TOTP_ALGORITHM` (default `SHA1`, which authenticator apps expect).
- **External identity users** (PKI, OIDC) skip local MFA only when they sign in with their
  native method. If such an account falls back to a local password, local MFA applies.
- **Service accounts** never sign in, so MFA does not apply to them; see
  [Service tokens](./service-tokens.md).

## Sessions

Each user sees their own sessions (device, address, last activity) in
**Settings → Profile & Security** and can revoke any. Administrators can list and revoke another account's sessions
from the Users section. Changing a credential or a privilege revokes sessions automatically.
