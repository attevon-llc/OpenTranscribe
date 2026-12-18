---
title: "Multi-factor authentication"
description: "Multi-factor authentication"
---

Part of [Authentication Overview](./overview.md).

## Multi-factor authentication

TOTP per RFC 6238 (Google Authenticator, Authy, Microsoft Authenticator), with one-time backup
codes.

| Setting | Default |
|---|---|
| `mfa_enabled` | `false` |
| `mfa_required` | `false` |
| `mfa_required_for_admins` | `false` (administrators must use MFA even when `mfa_required` is off; no effect while `mfa_enabled` is off) |
| `mfa_issuer_name` | `OpenTranscribe` |
| `mfa_backup_code_count` | 10 |
| `mfa_token_expire_minutes` | 5 |

- **`mfa_required` is enforced at the server**, not just in the SPA. A user who has not enrolled
  receives a short-lived, enrolment-scoped half-token that authorizes only `/mfa/setup` and
  `/mfa/verify-setup`; completing enrolment issues the session. An API client that ignores the
  hint gets nothing.
- **Every token carries a purpose claim and every consumer checks it.** Access, refresh and MFA
  tokens are signed with the same key, so the claim is the only thing separating them.
- **PKI and OIDC users bypass local MFA only when they used their native method.** If they fall
  back to a local password, MFA applies.
- TOTP codes are single-use; the MFA half-token's JTI is blacklisted after verification.

## Security Settings

The **Security** section in the user settings area manages per-user MFA. Deployment-wide
security policy lives in the Authentication section above.

### MFA setup flow

1. A super admin enables MFA at **Authentication → Local Auth → Multi-Factor Authentication (MFA)** (**Enable TOTP-based MFA**; **Require MFA for administrators** and **Require MFA for all users** make it mandatory)
2. Users see the MFA setup option in their **Security** settings
3. Click **Enable MFA** to generate a QR code
4. Scan with any TOTP authenticator app (Google Authenticator, Microsoft Authenticator, Authy)
5. Enter the 6-digit code to confirm
6. Save the generated **backup codes** — they are shown only once

### MFA details

- **Standard**: RFC 6238 TOTP, 6-digit codes, single-use (a code cannot be replayed inside its
  step window)
- **Backup codes**: one-time-use recovery codes; a code used to disable MFA is consumed
- **Disable**: requires a valid TOTP code or backup code
- **Required MFA is enforced at the server.** With `mfa_required` on, a user who has not
  enrolled receives an enrolment-scoped half-token that authorizes only the two setup endpoints
  — an API client that ignores the hint gets no session
- **External IdP users**: PKI and OIDC users bypass local MFA **only when they authenticated
  with their native method**. If such an account falls back to a local password, local MFA
  applies
- **Admin reset**: Settings → User Management → Reset MFA clears a user's enrolment so they can re-enrol

### Active sessions

Every user sees their own sessions (device, IP, last activity) in **Settings → Profile & Security** and can
revoke any of them. Admins can list and revoke another account's sessions from the Users
section; changing a credential or a privilege revokes sessions automatically.
