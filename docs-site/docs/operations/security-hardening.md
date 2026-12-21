---
title: Security Hardening
description: Security best practices and compliance checklist
---

Security practice for production deployments: a checklist, authentication, network, data protection, API and container security, and audit.

## Security Checklist

Use this checklist before deploying to production.

### Pre-Deployment

- [ ] Change all default passwords (database, object store, Redis, admin account)
- [ ] Generate a strong `JWT_SECRET_KEY` (minimum 64 characters): `openssl rand -hex 64`
- [ ] Generate a strong `ENCRYPTION_KEY`: `openssl rand -hex 32`

:::tip
The installer (`setup-opentranscribe.sh`) generates all of these automatically on fresh
install, including the object store encryption key. The items above only need manual attention if you
created `.env` by hand from `.env.example` — the backend refuses to start in production mode
if placeholder keys are detected.
:::
- [ ] Leave `ENVIRONMENT` unset (it defaults to `production`, which turns debug off and enforces the secret and Redis-password checks); only the dev override sets it to `development`
- [ ] Configure TLS certificates for HTTPS
- [ ] Leave `CORS_ORIGINS` unset unless a frontend is served from a different origin (hardened default: none)
- [ ] Configure trusted proxies / host validation for your domain(s) (nginx `server_name`; see `configuration/nginx-setup.md`) — there is no `ALLOWED_HOSTS` env var
- [ ] Leave `ENABLE_API_DOCS` unset: in a hardened deployment the Swagger UI, ReDoc and OpenAPI schema (`/api/docs`, `/api/redoc`, `/api/openapi.json`) are not published unless it is set to `true`. (The `/docs/` path on NGINX is the embedded documentation site, not the API docs.)

### Authentication

- [ ] Enable MFA enforcement for admin accounts (at minimum)
- [ ] Choose a password policy level that matches your compliance regime (see [Password policy](../configuration/password-policy.md))
- [ ] Set account lockout threshold (recommended: 5 failed attempts)
- [ ] Configure session timeout (recommended: 30 minutes for sensitive environments)
- [ ] Enable audit logging

### Infrastructure

- [ ] Restrict exposed ports to only what is necessary (typically 443 only)
- [ ] Configure firewall rules for Docker networks
- [ ] Enable container health checks
- [ ] Set up log aggregation and monitoring
- [ ] Schedule regular backups with encryption
- [ ] Plan credential rotation schedule

## Authentication Hardening

### MFA Enforcement

TOTP-based MFA works with standard authenticator apps. In **Settings > Authentication > Local Auth > Multi-Factor Authentication (MFA)** enable *Enable TOTP-based MFA*, then *Require MFA for all users* (high-security environments) or *Require MFA for administrators* (standard deployments); optional MFA suits development only. Backup codes (8 characters, the *Backup Codes* setting, default 10) are stored hashed (bcrypt, or PBKDF2-SHA256 when `FIPS_MODE=true`) and are single-use.

### Password Policy and Current NIST Guidance

Rules are set by a **level** (`basic`, `standard`, `hardened`, `custom`) in **Settings > Authentication > Local Auth** or with `PASSWORD_POLICY_PROFILE`; values, the NIST and STIG mapping and the blocklist are in [Password policy](../configuration/password-policy.md). `standard` follows NIST SP 800-63B Revision 4 (long passphrases, no composition rules, no forced rotation, breached-password screening); `hardened` follows DoD STIG and FedRAMP style rules. A fresh install gets `standard`; an install without `PASSWORD_POLICY_PROFILE` keeps `hardened`.

### Account Lockout

Protects against brute-force attacks:

```bash
ACCOUNT_LOCKOUT_THRESHOLD=5         # Lock after N failed attempts
ACCOUNT_LOCKOUT_DURATION_MINUTES=15 # Lockout duration in minutes
ACCOUNT_LOCKOUT_PROGRESSIVE=true    # Escalate duration on repeated lockouts
ACCOUNT_LOCKOUT_MAX_DURATION_MINUTES=1440  # Progressive lockout ceiling (24h)
```

Lockout events are recorded in the audit log; administrators can unlock accounts in the admin panel.

### Session Management

- **Access tokens**: short-lived JWTs (default 60 minutes; shorten with *Token Expiry* in **Settings > Authentication > Sessions**).
- **Timeouts**: sessions end after 15 minutes idle (`SESSION_IDLE_TIMEOUT_MINUTES`) or 8 hours total (`SESSION_ABSOLUTE_TIMEOUT_MINUTES`).
- **Refresh tokens** rotate on each use (default lifetime 7 days); all sessions end on password change; concurrent sessions can be limited per user.

## Network Security

The Port Exposure reference is on [Ports, services and proxy routes](../configuration/ports-and-services.md#port-exposure).

### Docker Network Isolation

OpenTranscribe uses a single Docker bridge network. The datastores are reached over that network (`postgres:5432`, `redis:6379`, `minio:9000`, `opensearch:9200`); their loopback-only host mappings exist for local tooling. To drop one entirely, remove it with your own compose override.

LLM Firewall (Self-Hosted Models): see [Run a self-hosted LLM server](./self-hosted-llm.md).

### TLS Configuration

Set `NGINX_SERVER_NAME` and the certificate paths in `.env` and start production (`./opentr.sh start prod --build`); the NGINX overlay is added automatically. Certificates should come from a trusted CA for public deployments, be renewed before expiry (certbot or similar) and use TLS 1.2 or higher.

## Data Protection

### Where Your Data Lives

Transcripts and personal data exist in **several places**, not just the database. An at-rest
encryption strategy must cover all of them:

| Store | Sensitive content | At-rest encryption |
|---|---|---|
| **PostgreSQL** | Transcript text, summaries, speaker names, user emails | No native encryption — use volume/disk encryption (below) |
| **OpenSearch** | Full transcript text (search index) + embeddings | No native encryption — use volume/disk encryption (below) |
| **Object store (Silo)** | Original media files, exports, thumbnails | **AES-256-GCM server-side encryption, enabled by default** |
| **Redis** | In-flight task payloads, notifications | Volume/disk encryption (if persistence enabled) |
| **Backups** | Complete database dump (all transcripts) | `./opentranscribe.sh backup --encrypt` (GPG AES-256) |

### Encryption at Rest

**Object store** (media files): server-side AES-256-GCM encryption is on by default; the installer generates `MINIO_KMS_SECRET_KEY` and the store does not start without a key. Manual setup and key custody: [Object store security](./s3-quarantine.md#encryption-at-rest).

**Database fields**: Sensitive fields (API keys, TOTP secrets, LLM provider credentials,
watch-source passwords) are encrypted at the application layer using AES-256-GCM with:
- a 256-bit key per secret, derived from `ENCRYPTION_KEY` and a random 128-bit salt with
  HKDF-SHA256 (RFC 5869; the two-step KDF of NIST SP 800-56C Rev. 2)
- 96-bit random nonce per encryption
- 128-bit authentication tag

Data format: `v4:base64(salt):base64(nonce):base64(ciphertext+tag)`

Secrets saved by 0.6.x and earlier are `v3:` (the same layout, key derived with PBKDF2-SHA256, 600,000 iterations); they still decrypt and become `v4:` when next saved. `ENCRYPTION_KEY` is key material, not a password: HKDF does not slow guessing, so generate it (`openssl rand -hex 32`) and never type one by hand.

**PostgreSQL and OpenSearch data directories** have no built-in at-rest encryption; encrypt the layer beneath them: LUKS/dm-crypt (or FileVault, BitLocker) on the host, the Docker volume directories (`POSTGRES_DATA_PATH`, `OPENSEARCH_DATA_PATH`) on an encrypted filesystem, or the cloud provider's volume encryption.

Note: transcript *text* in PostgreSQL/OpenSearch is intentionally **not** encrypted at the
application layer — full-text search, semantic search, and LLM features require the backend to
read it. Access is protected by authentication, per-user authorization on every query, and
audit logging. For masking PII/profanity at display and export time, see
[Content Redaction](../features/content-redaction.md).

### Encryption in Transit

Client to NGINX uses TLS 1.2+; NGINX to backend is the internal Docker network. Enable `sslmode=require` for the backend to PostgreSQL, TLS on the object store, and HTTPS on OpenSearch.

### Backup Encryption

Backups contain **every user's transcripts in plaintext SQL**; encrypt any that leave the host. `./opentranscribe.sh backup --encrypt` pipes `pg_dump` into GPG (AES-256, passphrase prompt) so the plaintext never touches disk; `restore` detects `.gpg` files and decrypts them. Keep the passphrase in a password manager: without it the backup is unrecoverable.

## API Security

### Rate Limiting

Requests are rate-limited per client. The defaults from `.env.example` are 100 per minute for the
API (`RATE_LIMIT_API_PER_MINUTE`), 10 per minute for authentication
(`RATE_LIMIT_AUTH_PER_MINUTE`), 60 for the sign-in methods list, 60 for directory lookups and 30
for search. `RATE_LIMIT_TRUSTED_PROXIES` must list your reverse proxy, or client addresses are read
from the socket peer. `.env.example` has the full list.

### CORS Configuration

The SPA and API share an origin, so no CORS entry is needed. With `CORS_ORIGINS` unset a hardened deployment allows **no** cross-origin origins (development allows the Vite origins). Set it only when a frontend lives on a different origin, listing exactly that origin; `*` is refused at startup. The resolved list is logged at startup. See [CORS Origins](../configuration/environment-variables.md#cors-origins).

### Content Security Policy

The single-page app ships its own CSP, generated by SvelteKit from `csp` in `frontend/kit.config.js` and emitted as a `<meta http-equiv="content-security-policy">` in hash mode, so `script-src` needs no `'unsafe-inline'`. Key directives: `default-src 'self'`; `script-src 'self' 'wasm-unsafe-eval'` plus the bootstrap hash (`wasm-unsafe-eval` is for the FFmpeg.wasm worker); `connect-src 'self'` (same-origin API and the notifications WebSocket; bare `ws:`/`wss:` sources are deliberately absent, since they would allow a socket to any host, and `npm run build` fails if one reappears); `object-src 'none'`, `base-uri 'self'`, `form-action 'self'`.

`frame-ancestors` is invalid in a `<meta>` policy; `X-Frame-Options: SAMEORIGIN` covers clickjacking. The reverse-proxy overlay (`nginx/site.conf.template`) also sends a CSP **header** and the other security headers (`X-Content-Type-Options`, `Referrer-Policy`, `Permissions-Policy`, HSTS); the browser enforces both, so a source must pass each. Exact values: [Production Deployment: CSP and Security Headers](./production-deployment.md#10-csp-and-security-headers). If you rewrite `connect-src` in nginx, give an explicit scheme and host (for example `wss://realtime.example.com`), never a bare scheme, and if you terminate TLS on another proxy carry the headers over.

OpenTranscribe validates all inputs with Pydantic schemas; uploads are checked for file type (allowed MIME types), size (configurable, default 15GB) and filename.

## Container Security

### Non-Root Execution

Backend containers run as `appuser` (UID 1000, GID 999: the Dockerfile uses `groupadd -r`) with the `video` group for GPU access, which limits the impact of a container escape. For model cache permission problems run `./scripts/ops/fix-model-permissions.sh`.

### Image Security

Production images are multi-stage with minimal bases and no secrets baked in (secrets arrive as environment variables or mounted files); rebuild base images periodically for patches. Published images are signed with cosign and carry an SBOM attestation, and the scan reports and the OpenVEX statements for FFmpeg findings are described in [Verify our container images](./verify-images.md). Scan your own pull with `trivy image davidamacey/opentranscribe-backend:latest`.

## Audit and Compliance

### Audit Logging

All authentication events are logged (login attempts with IP, password changes and resets, MFA enrollment and removal, lockouts, session creation and termination) together with administrative actions (user management, settings changes).

Events are written to PostgreSQL first and indexed into OpenSearch in the background
([how](./audit-outbox.md#governance-audit-outbox)), so a slow or unavailable OpenSearch neither
slows requests nor loses events.

Events are viewable and exportable (CSV or JSON) in **Settings > Audit Logs**; an organization admin can export their own organization's events. Log format supports integration with SIEM systems (Splunk, ELK, etc.).

### Log Retention

`AUDIT_LOG_RETENTION_DAYS` controls retention of the prunable Postgres audit tables (`auth_config_audit`, `support_access_use`): `0` (default) keeps them forever, any other value must be at least 365 and is enforced by the database. The daily sweep also deletes OpenSearch `audit-logs-YYYY.MM` indices whose month ended more than that many days ago (with `AUDIT_LOG_TO_OPENSEARCH` on); see [Audit integrity](./audit-integrity.md#retention). The local fallback file is not pruned: rotate it with your log tooling. Set the value to at least your compliance regime's minimum. Table protection: [Audit record integrity](audit-integrity.md).

FedRAMP/NIST Controls Mapping: see [FedRAMP and NIST controls mapping](../compliance/controls-mapping.md).

### GDPR, secrets and FIPS

Erasure is recorded in a durable ledger, deferred under a legal hold, reconciled after a restore and receipted per store: [GDPR Erasure and Receipts](./gdpr-erasure.md). Secrets: [Rotate credentials and secrets](./credential-rotation.md). FIPS 140-3 approved cryptography: [FIPS mode](./fips-mode.md).

## Repository settings

Secret scanning, push protection, Dependabot alerts, private vulnerability reporting and branch protection are GitHub settings an owner switches on: [Repository settings](./repository-settings.md).

## Vulnerability Reporting

If you discover a security vulnerability in OpenTranscribe, **do not** open a public GitHub issue. Use GitHub's private vulnerability reporting (the "Report a vulnerability" link in the repository's `SECURITY.md`) and include a description, steps to reproduce, the potential impact, and a suggested fix if you have one.

The maintainers aim to acknowledge a report within 5 working days and agree a disclosure timeline once the impact is understood. Security fixes ship in a patch release of the latest released minor version only; older minors are not patched, so upgrading is the supported path (see [Upgrading](./upgrading.md)). Reporters are credited in the advisory if they ask.
