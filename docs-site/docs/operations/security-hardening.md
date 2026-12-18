---
title: Security Hardening
description: Security best practices and compliance checklist
---

This guide covers security best practices for production OpenTranscribe deployments, including authentication hardening, network security, data protection, and compliance considerations.

## Security Checklist

Use this checklist before deploying to production.

### Pre-Deployment

- [ ] Change all default passwords (database, MinIO, Redis, admin account)
- [ ] Generate a strong `JWT_SECRET_KEY` (minimum 64 characters): `openssl rand -hex 64`
- [ ] Generate a strong `ENCRYPTION_KEY`: `openssl rand -hex 32`

:::tip
The installer (`setup-opentranscribe.sh`) generates all of these automatically on fresh
install, including the MinIO encryption key. The items above only need manual attention if you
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

OpenTranscribe supports TOTP-based multi-factor authentication compatible with standard authenticator apps (Google Authenticator, Microsoft Authenticator, Authy).

**Configuration options:**

| Setting | Description | Recommended |
|---------|-------------|-------------|
| MFA required for all users | Every user must enroll in MFA | High-security environments |
| MFA required for admins only | Only admin-role users must enroll | Standard deployments |
| MFA optional | Users can opt in | Development only |

Configure in **Settings > Authentication > Local Auth > Multi-Factor Authentication (MFA)**: *Enable TOTP-based MFA*, *Require MFA for all users*, and *Require MFA for administrators*.

Backup codes are generated during enrollment (8 characters each; the number is the *Backup Codes* setting, default 10). They are stored hashed (bcrypt, or PBKDF2-SHA256 when `FIPS_MODE=true`) and are single-use.

### Password Policies

Password rules are set by a **level** (`basic`, `standard`, `hardened`, `custom`) in **Settings > Authentication > Local Auth** or with `PASSWORD_POLICY_PROFILE`. The values, the NIST and STIG mapping and the offline blocklist are in [Password policy](../configuration/password-policy.md). Passwords are hashed with bcrypt over a SHA-256 pre-hash (which removes bcrypt's 72-byte limit); in [FIPS mode](./fips-mode.md) PBKDF2-SHA256 with 600,000 iterations is used instead.

### Account Lockout

Protects against brute-force attacks:

```bash
ACCOUNT_LOCKOUT_THRESHOLD=5         # Lock after N failed attempts
ACCOUNT_LOCKOUT_DURATION_MINUTES=15 # Lockout duration in minutes
ACCOUNT_LOCKOUT_PROGRESSIVE=true    # Escalate duration on repeated lockouts
ACCOUNT_LOCKOUT_MAX_DURATION_MINUTES=1440  # Progressive lockout ceiling (24h)
```

Lockout events are recorded in the audit log. Administrators can manually unlock accounts through the admin panel.

### Session Management

- **Access tokens**: Short-lived JWT tokens (default 60 minutes; shorten with *Token Expiry* in **Settings > Authentication > Sessions** for high-security environments)
- **Idle and absolute timeouts**: sessions end after 15 minutes idle (`SESSION_IDLE_TIMEOUT_MINUTES`) or 8 hours total (`SESSION_ABSOLUTE_TIMEOUT_MINUTES`)
- **Refresh tokens**: Rotated on each use, preventing token replay (default lifetime 7 days)
- **Session invalidation**: All sessions terminated on password change
- **Concurrent sessions**: Optionally limit active sessions per user

## Network Security

### Port Exposure

In production, expose only the minimum required ports. The compose files publish some host ports by default, so this needs checking rather than assuming:

| Port | Service | Default binding |
|------|---------|-----------------|
| 443 | NGINX (HTTPS) | All interfaces (public) |
| 80 | NGINX (HTTP redirect) | All interfaces (redirect to 443 only) |
| 5174 (`BACKEND_PORT`) | Backend API | `127.0.0.1` (`BACKEND_BIND_HOST`) |
| 5183 (`DOCS_PORT`) | Docs container | `127.0.0.1` (`DOCS_BIND_HOST`) |
| 5173 (`FRONTEND_PORT`) | Frontend container | All interfaces when it is the front door; `127.0.0.1` behind the NGINX overlay (`FRONTEND_BIND_HOST`) |
| 5176 / 5177 | PostgreSQL / Redis | `127.0.0.1` only |
| 5178 / 5179 | MinIO API / console | `127.0.0.1` only |
| 5180 / 5181 | OpenSearch API / admin | `127.0.0.1` only |
| 5175 | Flower | `127.0.0.1` only |

Unsetting a `*_PORT` variable does not remove its mapping (each is written `${VAR:-default}`). See [Production Deployment: Restricting Exposed Ports](./production-deployment.md#restricting-exposed-ports).

### Docker Network Isolation

OpenTranscribe uses a single Docker bridge network. The datastores are reached over that network (`postgres:5432`, `redis:6379`, `minio:9000`, `opensearch:9200`); their loopback-only host mappings exist for local tooling. To drop one entirely, remove it with your own compose override.

### LLM Firewall (Self-Hosted Models)

When running vLLM or Ollama on the host machine, Docker containers need firewall rules to reach the LLM server.

**Restrictive approach -- allow only Docker containers:**

```bash
# Allow vLLM only from Docker network
sudo ufw allow from 172.17.0.0/16 to any port 8000 proto tcp comment 'vLLM from Docker'

# Allow Ollama only from Docker network
sudo ufw allow from 172.17.0.0/16 to any port 11434 proto tcp comment 'Ollama from Docker'
```

**Alternative -- use Docker bridge IP in configuration:**

Instead of `localhost`, configure the LLM endpoint as:
- `http://172.17.0.1:8000/v1` (Docker bridge gateway on Linux)
- `http://host.docker.internal:8000/v1` (Docker Desktop on macOS/Windows)

Or add `extra_hosts` to relevant services in `docker-compose.yml`:

```yaml
services:
  backend:
    extra_hosts:
      - host.docker.internal:host-gateway
  celery-nlp-worker:
    extra_hosts:
      - host.docker.internal:host-gateway
```

:::tip
Both the `backend` and `celery-nlp-worker` containers need access to the LLM server. The Settings UI test runs from `backend`, but actual summarization runs from `celery-nlp-worker`.
:::

### TLS Configuration

For production deployments with NGINX:

```bash
# Set NGINX_SERVER_NAME and the certificate paths in .env, then start production;
# the NGINX overlay is added automatically (see Production Deployment).
./opentr.sh start prod --build
```

Ensure TLS certificates are:
- From a trusted CA (not self-signed) for public deployments
- Renewed before expiration (automate with certbot or similar)
- Using TLS 1.2 or higher (TLS 1.0 and 1.1 should be disabled)

## Data Protection

### Where Your Data Lives

Transcripts and personal data exist in **several places**, not just the database. An at-rest
encryption strategy must cover all of them:

| Store | Sensitive content | At-rest encryption |
|---|---|---|
| **PostgreSQL** | Transcript text, summaries, speaker names, user emails | No native encryption — use volume/disk encryption (below) |
| **OpenSearch** | Full transcript text (search index) + embeddings | No native encryption — use volume/disk encryption (below) |
| **MinIO** | Original media files, exports, thumbnails | **AES-256-GCM server-side encryption, enabled by default** |
| **Redis** | In-flight task payloads, notifications | Volume/disk encryption (if persistence enabled) |
| **Backups** | Complete database dump (all transcripts) | `./opentranscribe.sh backup --encrypt` (GPG AES-256) |

### Encryption at Rest

**MinIO Storage** (media files): Server-side AES-256-GCM encryption is **enabled automatically
by the installer**, which generates `MINIO_KMS_SECRET_KEY`. `MINIO_KMS_AUTO_ENCRYPTION` is `on`
unless `.env` turns it off, so MinIO does not start without a key. Manual configuration:

```bash
# .env configuration
MINIO_KMS_SECRET_KEY=opentranscribe-key:$(openssl rand -base64 32)
MINIO_KMS_AUTO_ENCRYPTION=on
```

**Database fields**: Sensitive fields (API keys, TOTP secrets, LLM provider credentials,
watch-source passwords) are encrypted at the application layer using AES-256-GCM with:
- a 256-bit key per secret, derived from `ENCRYPTION_KEY` and a random 128-bit salt with
  HKDF-SHA256 (RFC 5869; the two-step KDF of NIST SP 800-56C Rev. 2)
- 96-bit random nonce per encryption
- 128-bit authentication tag

Data format: `v4:base64(salt):base64(nonce):base64(ciphertext+tag)`

Secrets saved by 0.6.x and earlier are `v3:` (the same layout, key derived with PBKDF2-SHA256 at
600,000 iterations). They still decrypt, and each process derives a `v3:` key once and keeps it
in memory, so a stored key no longer costs a PBKDF2 run on every use. A `v3:` secret becomes
`v4:` the next time it is saved. `ENCRYPTION_KEY` is key material, not a password: HKDF does not
slow down guessing, so generate it (`openssl rand -hex 32`, as the installer does) and never
type one by hand.

**PostgreSQL and OpenSearch data directories**: Vanilla PostgreSQL and OpenSearch have **no
built-in at-rest encryption**. The standard approach is encrypting the storage layer beneath
them:

- **Full-disk encryption**: LUKS/dm-crypt on the host (or FileVault on macOS, BitLocker on
  Windows). Protects against stolen or improperly decommissioned disks; transparent to Docker.
- **Encrypted volumes**: Place the Docker volume directories (`POSTGRES_DATA_PATH`,
  `OPENSEARCH_DATA_PATH`, etc.) on an encrypted filesystem or encrypted block device.
- **Cloud block storage**: If running on cloud VMs, enable the provider's volume encryption
  (e.g., encrypted EBS).

Note: transcript *text* in PostgreSQL/OpenSearch is intentionally **not** encrypted at the
application layer — full-text search, semantic search, and LLM features require the backend to
read it. Access is protected by authentication, per-user authorization on every query, and
audit logging. For masking PII/profanity at display and export time, see
[Content Redaction](../features/content-redaction.md).

### Encryption in Transit

All inter-service communication should use TLS in production:

- **Client to NGINX**: TLS 1.2+ (configured in NGINX)
- **NGINX to backend**: Internal Docker network (trusted)
- **Backend to PostgreSQL**: Enable `sslmode=require` in database connection string
- **Backend to MinIO**: Configure MinIO with TLS certificates
- **Backend to OpenSearch**: Enable HTTPS for OpenSearch

### Backup Encryption

Database backups contain **every user's transcripts in plaintext SQL**. Encrypt any backup
that leaves the host:

```bash
# Encrypted backup - pg_dump is piped directly into GPG (AES-256);
# the plaintext dump never touches disk. Prompts for a passphrase.
./opentranscribe.sh backup --encrypt

# Restore - .gpg files are detected and decrypted automatically
./opentranscribe.sh restore backups/opentranscribe_backup_YYYYMMDD_HHMMSS.sql.gpg
```

Store the passphrase in a password manager — an encrypted backup without its passphrase is
unrecoverable.

## API Security

### Rate Limiting

Requests are rate-limited per client. The defaults from `.env.example` are 100 per minute for the
API (`RATE_LIMIT_API_PER_MINUTE`), 10 per minute for authentication
(`RATE_LIMIT_AUTH_PER_MINUTE`), 60 for the sign-in methods list, 60 for directory lookups and 30
for search. `RATE_LIMIT_TRUSTED_PROXIES` must list your reverse proxy, or client addresses are read
from the socket peer. `.env.example` has the full list.

### CORS Configuration

The SPA and API are served from the same origin, which needs no CORS entry. With
`CORS_ORIGINS` unset, a hardened deployment allows **no** cross-origin origins (development
defaults to the Vite dev server's origins). Set it only when a frontend is served from a
different origin, and list exactly that origin:

```bash
# .env - only when the frontend lives on a different origin
CORS_ORIGINS=https://transcribe.yourdomain.com
```

Never use `*` (wildcard) in production; the backend refuses to start with it. The resolved list
is logged at startup (`CORS allowed origins: ...`). See
[CORS Origins](../configuration/environment-variables.md#cors-origins).

### Content Security Policy

The single-page app ships its own Content Security Policy. It is generated by SvelteKit from `csp` in `frontend/kit.config.js` and emitted as a `<meta http-equiv="content-security-policy">` in the built `index.html`, in hash mode, so the inline SPA bootstrap is hashed and `script-src` needs no `'unsafe-inline'`. Key directives include:

- `default-src 'self'` -- baseline restriction to same-origin resources
- `script-src 'self' 'wasm-unsafe-eval'` -- plus the bootstrap's hash; `wasm-unsafe-eval` is for the FFmpeg.wasm worker
- `connect-src 'self'` -- same-origin API calls and the real-time notifications WebSocket. Under CSP Level 3, `'self'` matches `ws:`/`wss:` on the page's own host, which is all the socket needs (its URL is built from the page's location). Bare `ws:`/`wss:` sources are deliberately absent: they would allow a socket to **any** host, and `npm run build` fails if one reappears.
- `object-src 'none'`, `base-uri 'self'`, `form-action 'self'` -- defense-in-depth directives

`frame-ancestors` is not valid in a `<meta>` policy; `X-Frame-Options: SAMEORIGIN` from the frontend nginx covers clickjacking. The optional reverse-proxy overlay (`nginx/site.conf.template`) additionally sends a CSP **header**; the browser enforces both, so a source must be allowed by each. The Vite dev server (`./opentr.sh start dev`) sends the same policy as a response header instead of a `<meta>` tag. Its hot-reload socket is same-host, so `'self'` covers it too.

If you rewrite `connect-src` in nginx, add an explicit scheme and host (for example `wss://realtime.example.com`), never a bare scheme.


The shipped NGINX configuration (`nginx/site.conf.template`) already sends a CSP and the other security headers (`X-Frame-Options: SAMEORIGIN`, `X-Content-Type-Options`, `Referrer-Policy`, `Permissions-Policy`, HSTS). The exact values are listed in [Production Deployment: CSP and Security Headers](./production-deployment.md#10-csp-and-security-headers). If you terminate TLS on a different proxy, replicate them.

### Input Validation

OpenTranscribe validates all inputs through Pydantic schemas on the backend. File uploads are validated for:
- File type (allowed MIME types only)
- File size (configurable maximum, default 15GB)
- Filename sanitization

## Container Security

### Non-Root Execution

All backend containers run as `appuser` (UID 1000, GID 999 — the Dockerfile uses `groupadd -r`), not root:

- Reduces impact of container escape vulnerabilities
- Compliant with security scanning tools (Trivy, Snyk)
- User groups: `appuser`, `video` (for GPU access)

If you encounter permission issues with model cache directories:

```bash
./scripts/ops/fix-model-permissions.sh
```

### Image Security

- **Multi-stage builds**: Production images use multi-stage Dockerfiles to minimize attack surface
- **Minimal base images**: Only necessary runtime dependencies are included
- **No secrets in images**: All secrets are passed via environment variables or mounted files
- **Regular updates**: Base images should be rebuilt periodically to pick up security patches

### Supply chain

Published images are signed with cosign and carry an SBOM attestation; see [Verify our container images](./verify-images.md).

### Image Scanning

Scan images before deployment:

```bash
# Using Trivy
trivy image davidamacey/opentranscribe-backend:latest
trivy image davidamacey/opentranscribe-frontend:latest

# Using Docker Scout
docker scout cves davidamacey/opentranscribe-backend:latest
```

#### Findings recorded as fixed or not affected (VEX)

The images build FFmpeg from the upstream release (`backend/docker/ffmpeg.sh`). A fix can be
backported to the release branch we build while the NVD version range for the CVE only names the
later major release, and a scanner that matches by version reports it anyway; a CVE can also sit
in a component our build does not compile (it enables only the encoders, muxers, filters and
protocols the app uses). `security/vex/ffmpeg.openvex.json` is an [OpenVEX](https://github.com/openvex/spec)
document that records each such CVE as `fixed` or `not_affected` for exactly the FFmpeg version we
ship (`pkg:generic/ffmpeg@<version>`, the identifier grype assigns the libraries in
`/opt/ffmpeg/lib`), with the upstream evidence. Today it records CVE-2026-135736 (vf_deband) and
CVE-2026-135743 (af_dynaudnorm) as `not_affected` in FFmpeg 9.1: neither filter is compiled in,
and both fixes are in 9.1 anyway.

`scripts/security/security-scan.sh` passes every `security/vex/*.openvex.json` to grype with `--vex`, so the
release scan applies it; grype still lists the finding under `ignoredMatches` in its JSON report.
Apply it to your own scan the same way:

```bash
grype --vex security/vex/ffmpeg.openvex.json davidamacey/opentranscribe-backend:latest
```

A statement covers one FFmpeg version only: `backend/tests/unit/tooling/test_grype_vex.py` fails when the
pinned version changes, so each statement is reviewed again before a new FFmpeg ships.

## Audit and Compliance

### Audit Logging

All authentication events are logged for security monitoring:

- Login attempts (success and failure) with IP address
- Password changes and resets
- MFA enrollment and removal
- Account lockouts and unlocks
- Session creation and termination
- Administrative actions (user management, settings changes)

Events are written to PostgreSQL first and indexed into OpenSearch in the background
([how](./audit-integrity.md#governance-audit-outbox)), so a slow or unavailable OpenSearch neither
slows requests nor loses events.

Events are viewable and exportable (CSV or JSON) in **Settings > Audit Logs**; an organization admin can export their own organization's events. Log format supports integration with SIEM systems (Splunk, ELK, etc.).

### Log Retention

`AUDIT_LOG_RETENTION_DAYS` controls retention of the **prunable Postgres audit tables**
(`auth_config_audit`, `support_access_use`). `0` (the default) keeps them forever; any other
value must be at least 365 days and is enforced by the database itself. The same daily sweep
also deletes the OpenSearch `audit-logs-YYYY.MM` indices whose month ended more than that many
days ago (by exact index name, with `AUDIT_LOG_TO_OPENSEARCH` on), so the searchable audit trail
follows the same value; see [Audit integrity](./audit-integrity.md#retention). The local
fallback file is not pruned by the application: rotate it with your log tooling.

Set the value to at least the minimum that your own compliance regime sets.

See [Audit record integrity](audit-integrity.md) for how the database tables are protected
from being rewritten or deleted.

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
| **IA-5** (Authenticator Management) | Configurable password policy (complexity, history, expiration) — see [Password Policy and Current NIST Guidance](#password-policy-and-current-nist-guidance) below for how the shipped defaults relate to current guidance |
| **SC-12** (Cryptographic Key Establishment) | HKDF-SHA256 key derivation (SP 800-56C Rev. 2) |
| **SC-13** (Cryptographic Protection) | AES-256-GCM at rest, HMAC-SHA-256 (HS256) JWT signing -- both FIPS-approved; see [FIPS mode](./fips-mode.md#algorithm-requirements) |
| **SC-28** (Protection of Information at Rest) | Encrypted sensitive data fields |

The login banner and its classification label are configured in **Settings > Authentication > Local Auth > Login Banner**.

### Password Policy and Current NIST Guidance

Password rules are set by a level (`basic`, `standard`, `hardened`, `custom`). The `standard`
level follows NIST SP 800-63B Revision 4 (long passphrases, no composition rules, no forced
rotation, breached-password screening); `hardened` follows DoD STIG and FedRAMP style rules. A
fresh install gets `standard`; an install without `PASSWORD_POLICY_PROFILE` keeps `hardened`.
Levels, values and the standards mapping are in [Password policy](../configuration/password-policy.md).

### GDPR Compliance

Erasure requests are recorded in a durable ledger, deferred while a legal hold applies, reconciled
after a backup restore, and measured per store into a receipt. See
[GDPR Erasure and Receipts](./gdpr-erasure.md).

## Secrets Management

### Protecting the .env File

The `.env` file contains all sensitive configuration. Protect it:

```bash
# Restrict file permissions
chmod 600 .env
chown root:root .env

# Never commit to version control
# (.env is in .gitignore by default)
```

### Credential Rotation

Establish a rotation schedule for all credentials:

| Credential | Rotation Frequency | How to Rotate |
|-----------|-------------------|---------------|
| `JWT_SECRET_KEY` | 90 days | Update in `.env`, restart backend (invalidates all sessions) |
| `ENCRYPTION_KEY` | Do not rotate by editing `.env` | It decrypts every secret stored in the database (API keys, MFA secrets, backup and watch-source credentials). Changing it makes them permanently undecryptable; there is no automatic re-encryption. Back it up with your database backups |
| Database password | 90 days | Update in PostgreSQL and `.env`, restart all services |
| MinIO credentials | 90 days | Update in MinIO and `.env`, restart all services |
| Engine live-archive MinIO user (`ot-engine-archive`) | As needed; generated per deployment | Not in `.env`: `minio-init` generates it into the `engine_archive_credentials` volume and the engine reads it as a file. It can only write objects under `live-parts/` in the media bucket. Stop the stack, `docker volume rm <project>_engine_archive_credentials`, start it: a new secret is generated and set ([The session archive](./engine-preview.md#the-session-archive)) |
| LLM API keys | Per provider policy | Update in **Settings → LLM Provider Configuration** |

### Avoiding Secrets in Logs

OpenTranscribe redacts sensitive values from log output. When adding custom integrations, never log:
- API keys or tokens
- Passwords or password hashes
- Encryption keys
- User session tokens
- TOTP secrets or backup codes

## FIPS 140-3 mode

For government and high-security deployments OpenTranscribe can run with FIPS 140-3 approved
cryptographic operations. See [FIPS mode](./fips-mode.md).

## Vulnerability Reporting

If you discover a security vulnerability in OpenTranscribe, **do not** open a public GitHub issue. Use GitHub's private vulnerability reporting (the "Report a vulnerability" link in the repository's `SECURITY.md`) and include a description, steps to reproduce, the potential impact, and a suggested fix if you have one.

The maintainers aim to acknowledge a report within 5 working days and agree a disclosure timeline once the impact is understood. Security fixes ship in a patch release of the latest released minor version only; older minors are not patched, so upgrading is the supported path (see [Upgrading](./upgrading.md)). Reporters are credited in the advisory if they ask.
