---
title: "FedRAMP and NIST controls mapping"
description: "FedRAMP and NIST controls mapping"
---

Part of [Security Hardening](../operations/security-hardening.md).

### FedRAMP/NIST Controls Mapping

OpenTranscribe includes features that map to NIST 800-53 controls:

| Control | Implementation |
|---------|---------------|
| **AC-2** (Account Management) | User management, role assignment, account disable |
| **AC-7** (Unsuccessful Login Attempts) | Account lockout after configurable threshold |
| **AC-8** (System Use Notification) | Login banner with a free-text classification label (UNCLASSIFIED by default) that every user must acknowledge |
| **AC-12** (Session Termination) | Configurable idle (15 min) and absolute (8 h) session timeouts |
| **AU-2/AU-3** (Audit Events) | Comprehensive audit logging with timestamps and source IPs |
| **IA-2** (Identification and Authentication) | Multi-factor authentication, PKI/CAC support |
| **IA-5** (Authenticator Management) | Configurable password policy (complexity, history, expiration) — see [Password Policy and Current NIST Guidance](../operations/security-hardening.md#password-policy-and-current-nist-guidance) below for how the shipped defaults relate to current guidance |
| **SC-12** (Cryptographic Key Establishment) | HKDF-SHA256 key derivation (SP 800-56C Rev. 2) |
| **SC-13** (Cryptographic Protection) | AES-256-GCM at rest, HMAC-SHA-256 (HS256) JWT signing -- both FIPS-approved; see [FIPS mode](../operations/fips-mode.md#algorithm-requirements) |
| **SC-28** (Protection of Information at Rest) | Encrypted sensitive data fields |

The login banner and its classification label are configured in **Settings > Authentication > Local Auth > Login Banner**.
