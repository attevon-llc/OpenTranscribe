---
title: FIPS 140-3 mode
description: Run OpenTranscribe with FIPS 140-3 approved cryptography, what changes, and how to verify it
---

For government and high-security deployments, OpenTranscribe supports FIPS 140-3 compliant cryptographic operations.

## Enabling FIPS Mode

```bash
# .env configuration
FIPS_MODE=true                      # THE master switch -- nothing below takes effect without it
FIPS_VERSION=140-3
PBKDF2_ITERATIONS_V3=600000        # NIST SP 800-132 2024 recommendation
ENCRYPTION_ALGORITHM_V3=AES-256-GCM # Authenticated encryption
FIPS_MIGRATION_MODE=compatible      # Accept both old and new formats during transition
FIPS_VALIDATE_ENTROPY=true          # Validate entropy sources
```

:::caution[`FIPS_MODE` is the switch, not `FIPS_VERSION`]
`FIPS_VERSION` defaults to `140-3` on **every** deployment, so a condition that reads it
alone can never be false. Every gate in the codebase therefore goes through one property,
`settings.fips_140_3_active` (= `FIPS_MODE and FIPS_VERSION == "140-3"`), and
`tests/unit/tooling/test_jwt_algorithm_single_owner.py` fails the build if a module reads
`FIPS_VERSION` directly. Set `FIPS_MODE=true`.
:::

:::caution[`ENCRYPTION_ALGORITHM_V3` is validated, not dispatched on]
`AES-256-GCM` is the only value this build implements, and it is not selectable. The
ciphertext envelopes (`v3:` and `v4:salt:nonce:ciphertext`) record **no algorithm field**, so decrypt
has to use exactly the algorithm encrypt used — switching would make every stored provider
key, TOTP secret and credential undecryptable. Naming any other algorithm therefore makes a
FIPS deployment **refuse to start**, rather than silently encrypt with something other than
what you configured.

`FIPS_VALIDATE_ENTROPY=true` (the default) makes that same startup check verify the OS
CSPRNG is usable and that `ENCRYPTION_KEY` and `JWT_SECRET_KEY` are plausibly random —
minimum length, distinct bytes, no repeated block or run, and a Shannon-entropy floor. A
failure names the offending variable and refuses the boot. Both checks are inert unless
`FIPS_MODE=true`. Generate keys with the installer or
`generate_encryption_key()`; a hand-typed passphrase will be rejected.
:::

## Approved algorithms, not a validated module

FIPS 140-3 has two tiers, and they are different claims:

| Tier | Description | When required |
|------|-------------|----------------|
| **FIPS-approved algorithms** | Uses algorithms on the FIPS 140-3 approved list | FedRAMP Moderate, most government systems |
| **FIPS 140-3 validated module** | Runs inside a CMVP-certified cryptographic module | FedRAMP High, DoD IL4+, classified systems |

**OpenTranscribe implements the first tier only.** Every algorithm below is FIPS-approved and the
choice is enforced at startup (a misconfigured algorithm or secret fails the boot instead of
degrading silently). That is not "FIPS 140-3 validated": validation needs the cryptographic
module itself to hold a CMVP certificate, a formal process this project has not undergone. A
deployment that requires a validated module must supply one at the host and container level (a
FIPS-enabled host, base images whose OpenSSL runs a validated provider); see
[NIST's list of validated modules](https://csrc.nist.gov/projects/cryptographic-module-validation-program/validated-modules)
for a module your platform can use.

## Algorithm Requirements

| Component | Non-FIPS default | FIPS 140-3 (`FIPS_MODE=true`) | Migration |
|-----------|------------------|-------------------------------|-----------|
| Password Hashing | bcrypt-SHA256 (cost 12) | PBKDF2-SHA256 (600k iter) | Auto-upgrade on login |
| Symmetric Encryption | AES-256-GCM | AES-256-GCM | Auto-upgrade on access |
| JWT Signing (**all** token types) | `JWT_ALGORITHM` (HS256) | `JWT_ALGORITHM` (HS256) | None needed -- see below |
| Token Hashing | SHA-512 | SHA-512 | n/a |
| MFA Backup Codes | bcrypt (cost 12) | PBKDF2-SHA256 (600k iter) | Existing bcrypt codes keep working |

### JWT signing is HS256, and that is FIPS-approved

Access, refresh and MFA tokens are all signed with **`JWT_ALGORITHM` -- HS256 by default,
in every mode, FIPS included.** This is a compliant configuration, not a gap:

- HMAC is approved by **FIPS 198-1**, and SHA-256 by **FIPS 180-4**.
- **NIST SP 800-57 Part 1 Rev. 5** rates HMAC-SHA-256 at 128 bits of security --
  comfortably above the 112-bit minimum **SP 800-131A Rev. 2** requires through 2030 and
  beyond.

Refresh tokens follow `JWT_ALGORITHM` like every other token type. While the migration window
is open (the default), verification accepts HS256 and HS512, so no session is signed out.

Two functions in `app/core/security.py` own these decisions, and every issuer and
verifier delegates to them:

- **`signing_algorithm(token_type)`** -- what gets signed. Returns `settings.JWT_ALGORITHM`
  for every token type, in every FIPS mode.
- **`accepted_algorithms(token_type)`** -- what gets accepted. The signing algorithm first,
  then the other configured algorithm and the historical HS256 default while the migration
  window is open.

`accepted_algorithms` is what the request-path verifiers (`get_current_user` /
`get_optional_current_user`), the WebSocket and SAML verifier (`verify_token`), the
refresh verifier, logout and the MFA half-token verifier all call, so acceptance can no longer be wider in one and narrower in
another. It previously could: under `FIPS_MIGRATION_MODE=strict` the WebSocket verifier
accepted only `JWT_ALGORITHM_V3`, which **no issuer in the codebase mints**, so a strict
deployment authenticated HTTP requests normally and refused every WebSocket handshake.

If your authorising official requires HS512 specifically, set it explicitly:

```bash
JWT_ALGORITHM=HS512
JWT_SECRET_KEY=<at least 64 bytes>   # HS512 needs a 512-bit key; startup warns if shorter
```

That one setting moves issuance and verification together, for all three token types.
While `FIPS_MIGRATION_MODE=compatible`, HS256 tokens issued before the change stay
verifiable, so a rolling restart does not sign anyone out; `strict` closes that window.
Logout honours the same window: a token signed under the previous algorithm is revoked
when its holder logs out (before v0.7.0 it was not, and stayed usable until it expired).

## Migration Process

1. **Set `FIPS_MIGRATION_MODE=compatible`** -- accepts both legacy and FIPS 140-3 formats
2. **Restart services** -- `./opentr.sh restart-backend`
3. **Monitor migration** -- users are upgraded automatically on next login. Token-algorithm
   fallbacks are audited as `legacy_algorithm_fallback` (with the algorithm actually used
   and the one now expected), which is how you know the window can be closed
4. **Switch to strict mode** when all users have been upgraded: `FIPS_MIGRATION_MODE=strict`

:::warning[What `strict` means, and what it does not]
`strict` narrows acceptance to **exactly the algorithm this deployment signs with** --
i.e. it closes the migration window. It does **not** mean "HS512 only": a deployment left
at the default `JWT_ALGORITHM=HS256` signs HS256, so strict accepts HS256 and refuses
HS512. Refusing what you issue is an outage, not a hardening.

So `strict` only refuses something once you have *also* set `JWT_ALGORITHM=HS512`. Turning
it on invalidates every token signed with the other algorithm immediately -- including
refresh tokens, which means active sessions must re-authenticate rather than refresh. Do
it in a maintenance window, after step 3 shows no more fallbacks.
:::

## TOTP Compatibility

TOTP uses SHA-1 by default per RFC 6238. This is FIPS-allowed because NIST SP 800-131A Rev. 2 permits SHA-1 for HMAC-based applications (SHA-1's collision weakness does not affect HMAC security). This ensures compatibility with standard authenticator apps.

For environments requiring SHA-256/SHA-512 TOTP (with compatible authenticator apps):

```bash
TOTP_ALGORITHM=SHA256  # or SHA512
```

## Verification

Run the FIPS 140-3 test suite (it runs by default with the backend suite and is part of the
full pre-merge gate; see `./scripts/test/run-integration-tests.sh`):

```bash
cd backend && pytest tests/api/test_fips_140_3.py -v
```

This checks password hashing algorithm and iterations, JWT signing algorithm, encryption algorithm, and token hash algorithm.

## Validated deployment (FedRAMP High, DoD IL4+)

A validated module is the platform's job, not the application's. The repository ships no FIPS
overlay or verification script; build them on your platform:

1. **Host:** a FIPS-enabled OS (RHEL or Rocky 9): `fips-mode-setup --enable`, reboot, then confirm
   `cat /proc/sys/crypto/fips_enabled` prints `1` and `update-crypto-policies --show` prints `FIPS`.
   Containers inherit the kernel flag.
2. **Images:** base images whose OpenSSL 3.x runs a validated FIPS provider (for example UBI 9).
   Test one with `docker run --rm <image> python3 -c "import hashlib; print(hashlib.algorithms_available)"`.
3. **Application:** `FIPS_MODE=true` and the settings in [Enabling FIPS mode](#enabling-fips-mode); run
   the verification above. Force TLS 1.2 or later at the proxy.
4. **Record** the boundary in your System Security Plan.

Not approved, so avoid: MD5, bcrypt, scrypt, Argon2 (passwords use PBKDF2-SHA256 here), EdDSA, TLS 1.0
and 1.1. Approved: AES, SHA-224/256/384/512, SHA-3, PBKDF2, HKDF, RSA 2048+, ECDSA P-256/384/521,
TLS 1.2 and 1.3.

| Symptom | Fix |
|---------|-----|
| "FIPS mode not enabled" in a container | Enable it on the host first (`fips-mode-setup --enable`, reboot) |
| "Algorithm not available" | Replace MD5 or SHA-1 with SHA-256 or better |
| Slow logins | PBKDF2 at 600k iterations is slower than bcrypt by design |

References: [NIST SP 800-132](https://csrc.nist.gov/publications/detail/sp/800-132/final),
[Red Hat system-wide crypto policies](https://access.redhat.com/documentation/en-us/red_hat_enterprise_linux/9/html/security_hardening/using-the-system-wide-cryptographic-policies_security-hardening),
[OpenSSL FIPS provider](https://www.openssl.org/docs/man3.0/man7/fips_module.html).
