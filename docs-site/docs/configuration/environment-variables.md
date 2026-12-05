---
---

# Environment Variables

Deployment variables for the `.env` file in your installation directory. **`.env.example` is the
complete, commented list**; this page explains the variables that need judgement. Authentication
methods, NGINX, password policy and mail each have their own page and are linked, not repeated.

## Where settings live

| Where | What | Notes |
|---|---|---|
| **Settings UI (database)** | Authentication methods, password policy, sessions, per-user ASR and LLM providers, retention, redaction policy, search mode | Wins over `.env`. Saved without a restart. |
| **`.env`** | Secrets, ports and bind hosts, storage, database, worker and GPU sizing, compliance switches | Read at start; restart the affected services. |
| **Coded default** | Everything else | `backend/app/core/constants.py` and `backend/app/schemas/auth_config.py` |

Where a section below says "Settings" the UI value takes precedence over the variable; variables
for settings that exist in the UI are a bootstrap seed and fallback, not an override.

## Core settings

| Variable | Default | Effect |
|---|---|---|
| `JWT_SECRET_KEY`, `ENCRYPTION_KEY` | generated on install | Token signing and encryption of stored secrets. The backend refuses to start in production with the placeholder values. Changing `ENCRYPTION_KEY` makes stored secrets unreadable. |
| `JWT_ALGORITHM` | `HS256` | Token signing algorithm. |
| `ENVIRONMENT` | `production` | Unset or unknown means production (debug off, secret checks on). Only the dev override sets `development`. |
| `FRONTEND_URL` | `http://localhost:5173` | Required in production: every mailed credential link is built from it. |
| `REDIS_URL` | empty | Full connection string for Redis Sentinel or Cluster. Empty assembles it from `REDIS_HOST`, `REDIS_PORT`, `REDIS_PASSWORD` and `REDIS_USE_TLS`. |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_USE_TLS` | unset, 587 | Fallback mail transport. Prefer the provider you designate under Settings > Authentication > Auth Email; see [Email delivery](../authentication/email-delivery.md). |
| `ABUSE_CONTACT_EMAIL` | empty | Contact address shown for abuse reports. |
| `TENANCY_MODE` | `auto` | `auto`, `single` or `multi`; see [Support access](../operations/support-access.md). |
| `FIPS_MODE` | `false` | Enables FIPS 140-3 cryptography; see [FIPS mode](../operations/fips-mode.md). |
| `TOKEN_REVOCATION_ENABLED` | `true` | Lets sign-out and password change revoke tokens before they expire. |
| `DO_NOT_TRACK`, `OPENTRANSCRIBE_TELEMETRY` | `1` in the images | Keep the anonymous usage report off; see [Telemetry](../operations/telemetry.md). |

## Ports

```bash
FRONTEND_PORT=5173
BACKEND_PORT=5174
FLOWER_PORT=5175
POSTGRES_PORT=5176
REDIS_PORT=5177
MINIO_PORT=5178
MINIO_CONSOLE_PORT=5179
OPENSEARCH_PORT=5180
OPENSEARCH_ADMIN_PORT=5181
DOCS_PORT=5183
```

## Network exposure, demo mode and usage report

| Variable | Default | Meaning |
|---|---|---|
| `BACKEND_BIND_HOST` | `127.0.0.1` | Address the API port (5174) listens on in production; `0.0.0.0` exposes it on the network, skipping the HTTPS proxy |
| `DOCS_BIND_HOST` | loopback | Same for the docs port (5183) |
| `FRONTEND_BIND_HOST` | loopback when HTTPS is set up, otherwise all interfaces | Same for the plain web UI port (5173) |
| `CHAT_MAX_CONCURRENT_STREAMS_GLOBAL` | `64` | Chat replies streaming at once across all API processes (0 turns the cap off) |
| `DEMO_MODE` | `false` | Public read-only demo: refuses writes with `403 demo_read_only`; see [Public demo](../operations/public-demo.md) |
| `DO_NOT_TRACK` | `1` in the images | Keeps the anonymous usage report off; `0` lets a super admin turn it on, see [Telemetry](../operations/telemetry.md) |

## HTTPS

`NGINX_SERVER_NAME`, `NGINX_HTTP_PORT`, `NGINX_HTTPS_PORT`, `NGINX_CERT_FILE` and `NGINX_CERT_KEY` are described in [NGINX setup](./nginx-setup.md), which owns them. `./opentranscribe.sh setup-ssl` configures them interactively.

## CORS Origins

`CORS_ORIGINS` lists the browser origins allowed to make **credentialed cross-origin** API calls. Every shipped deployment serves the SPA and the API from the same origin, which needs no CORS entry, so leave it unset unless your frontend is served from a different origin.

| `ENVIRONMENT` | `CORS_ORIGINS` unset resolves to |
|---|---|
| hardened (`production`, unset, or anything not listed below) | `[]` -- no cross-origin access |
| `development`, `dev`, `testing`, `test`, `local` | `http://localhost:5173`, `http://127.0.0.1:5173` (the Vite dev server) |

An explicit value always wins, as a comma-separated list (`CORS_ORIGINS=https://app.example.com,https://admin.example.com`) or a JSON list (`CORS_ORIGINS=["https://app.example.com"]`). A wildcard (`*`) is refused at startup in a hardened deployment. The backend logs the resolved list at startup as `CORS allowed origins: ...`.

The notifications WebSocket does not depend on this list: nginx and the Vite dev server forward the `Host` the browser used, and the backend admits a handshake whose `Origin` matches it. Opening the app at a LAN or server IP (`http://10.0.0.5:5173`, `https://box:5182`) therefore needs no `CORS_ORIGINS` entry.

## Access, Sessions, Uploads and Startup

These variables are in `.env.example` (commented out unless noted) and matter for how a deployment
is reached and locked down. Values saved in **Settings → Authentication** win over the environment
where noted.

| Variable | Default | Effect |
|---|---|---|
| `INITIAL_ADMIN_EMAIL` | `admin@example.com` | Email of the bootstrap `super_admin` created on first start. |
| `INITIAL_ADMIN_PASSWORD` | *(empty)* | Password for that account. Empty on a production (hardened) deployment generates a random one, logged once at startup, which must be changed at first sign-in. A development stack (`ENVIRONMENT=development`) seeds `admin@example.com` / `password` instead. |
| `ALLOW_OPEN_REGISTRATION` | `true` | Whether anyone can create an account from the registration page. Set `false` when an identity provider owns identity or accounts are admin-provisioned. Also in Settings → Authentication. |
| `REQUIRE_ACCOUNT_APPROVAL` | `false` | `true` makes new and just-in-time provisioned accounts wait for administrator approval before they can sign in. |
| `ALLOW_INSECURE_COOKIES` | `false` | Hardened deployments mark auth cookies Secure, which a browser drops over plain HTTP (sign-in appears to succeed, then no session). Set `true` only for a single-tenant install on a trusted LAN with no TLS in front; prefer [HTTPS](./nginx-setup.md). It relaxes nothing else. |
| `MAX_UPLOAD_BYTES` | `16106127360` (15 GB) | Server-side ceiling on an uploaded file, checked when the upload is prepared and again when it completes. `0` disables the limit. |
| `MAX_REQUEST_BODY_BYTES` | `1048576` (1 MiB) | Ceiling on every other request body (JSON and form requests), refused with `413` before the request is processed. The media upload and speaker-avatar routes keep their own limits. The bundled nginx configs cap `/api/` at `10m`, so raising this above 10 MiB also needs their `client_max_body_size` raised. |
| `ENABLE_API_DOCS` | unset | A hardened deployment hides Swagger UI, ReDoc and the OpenAPI schema (`/api/docs`, `/api/redoc`, `/api/openapi.json`). `true` publishes them. |
| `RUN_MIGRATIONS_ON_STARTUP` | `true` | Run Alembic migrations when the backend starts (single-container mode, and the dev stack). The shipped prod, lite and offline compose files run the one-shot `migrate` service first and set this `false` on the API; set it `false` wherever `python -m app.startup.migrate` runs as a separate step. `/health/ready` then answers 503 until the schema is at head. See [Upgrading](../operations/upgrading.md#how-migrations-run). |
| `MIGRATION_LOCK_TIMEOUT_S` | `900` | How long a migration runner waits for another runner's migration lock before it fails (migrate step exit code `3`, with the holding session named in the log). `0` waits forever. |
| `JWT_ACCESS_TOKEN_EXPIRE_MINUTES` | `60` | Access-token lifetime. |
| `JWT_REFRESH_TOKEN_EXPIRE_DAYS` | `7` | Refresh-token lifetime. |
| `SESSION_IDLE_TIMEOUT_MINUTES` | `15` | Idle timeout. |
| `SESSION_ABSOLUTE_TIMEOUT_MINUTES` | `480` | Absolute session lifetime. |
| `MAX_CONCURRENT_SESSIONS` | `5` | Sessions per user; `0` is unlimited. |
| `CONCURRENT_SESSION_POLICY` | `terminate_oldest` | `terminate_oldest` or `reject` once the limit is reached. |

Authentication-method variables (SAML, trusted-header proxy, PKI revocation, LDAP and OIDC group
mapping) are listed in `.env.example` and are normally set in Settings → Authentication instead; see
[Authentication Overview](../authentication/overview.md).

## Authentication

Authentication is configured in **Settings → Authentication** and stored encrypted in the
database; see [Authentication overview](../authentication/overview.md). The environment seeds a
fresh install and is the fallback:

| Priority | Source | Notes |
|---|---|---|
| 1 (wins) | Database (`auth_config`) | Set in Settings → Authentication; secrets encrypted; no restart |
| 2 | Environment variable | Bootstrap seed and fallback, a supported way to provision a new install |
| 3 | Coded default | `backend/app/schemas/auth_config.py` |

Each method's variables are in its own page:
[LDAP](../authentication/ldap.md), [OIDC](../authentication/oidc.md) (the older `KEYCLOAK_*` names
still work and win when both are set), [SAML](../authentication/saml.md),
[PKI](../authentication/pki.md), [trusted-header proxy](../authentication/proxy.md),
[mail](../authentication/email-delivery.md), [password policy](./password-policy.md).
Sessions, lockout, MFA and the login banner are in the
[overview](../authentication/overview.md); the variables are in `.env.example`
(`SESSION_*`, `ACCOUNT_LOCKOUT_*`, `MFA_*`, `LOGIN_BANNER_*`, `AUDIT_LOG_*`).

`PASSWORD_MIN_AGE_HOURS` (default `24`, `0` turns it off) is the number of hours a password must be
kept before it can be changed again. It applies to the `hardened` and `custom` password profiles
only; see [password policy](./password-policy.md).

### Rate limits

| Variable | Default | Effect |
|---|---|---|
| `RATE_LIMIT_ENABLED` | `true` | Master switch. |
| `RATE_LIMIT_API_PER_MINUTE` | `100` | General API limit. |
| `RATE_LIMIT_AUTH_PER_MINUTE` | `10` | Sign-in, per client address and username. |
| `RATE_LIMIT_TRUSTED_PROXIES` | empty | Proxy or load-balancer CIDRs allowed to set `X-Forwarded-For`. |

:::note[Rate limits behind a proxy or load balancer]
Sign-in is limited per client address **and** username (`RATE_LIMIT_AUTH_PER_MINUTE`), with a
per-address ceiling ten times that across all usernames, so people sharing one office or NAT
address do not use up each other's attempts. Token refresh is limited per signed-in user. Other
sign-in steps that have no identity yet (registration, password reset, single sign-on) are
limited per client address.

The client address comes from `X-Forwarded-For` only when the request arrives from an address in
`RATE_LIMIT_TRUSTED_PROXIES`, and is read from the right, skipping trusted hops
([MDN: X-Forwarded-For, selecting an IP address](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/X-Forwarded-For#selecting_an_ip_address)).
The bundled nginx overlays set it for their own network, and the bundled nginx **replaces**
`X-Forwarded-For` with the one address it saw, so a value typed by a client never reaches the
backend. The same list decides whose `X-Forwarded-Proto` is believed. The API server itself
runs with uvicorn's proxy-header handling off (`--no-proxy-headers`,
[uvicorn settings](https://www.uvicorn.org/settings/#http)), so the application sees the real
connecting host: PKI and trusted-header sign-in check that host against their own
`PKI_TRUSTED_PROXIES` / proxy allow-list, never the forwarded address.

**A load balancer or CDN in front of the bundled nginx** is configured in nginx, not here. Mount a
file into `/etc/nginx/conf.d/` of the nginx service (the `frontend` service when no HTTPS overlay
is loaded) with the
[nginx realip module](https://nginx.org/en/docs/http/ngx_http_realip_module.html):

```nginx
set_real_ip_from 10.0.1.0/24;      # your load balancer's subnet, nothing wider
real_ip_header X-Forwarded-For;
real_ip_recursive on;
```

nginx then uses the last address that is not one of your proxies, and passes only that one on.
Without it every request appears to come from the load balancer and all users share one
rate-limit address. Set `RATE_LIMIT_TRUSTED_PROXIES` yourself only for a proxy that talks to the
backend directly, in place of the bundled nginx. Never list a wide range that untrusted machines
can send from.
:::

## Object Storage

OpenTranscribe stores uploaded media in an S3-compatible bucket. `STORAGE_BACKEND=minio` (the
bundled, self-hosted MinIO container) is the default and remains fully backward compatible; a
native AWS S3 backend is also available for cloud deployments.

```bash
# Storage Backend Selection
STORAGE_BACKEND=minio  # minio (default, self-hosted) or s3 (native AWS S3 / S3-compatible)
```

### Buckets (both backends)

```bash
MEDIA_BUCKET_NAME=opentranscribe    # uploaded originals — the source of truth
CACHE_BUCKET_NAME=processed-videos  # regenerable derived assets and bulk-export ZIPs
```

Two buckets, on purpose: everything in `CACHE_BUCKET_NAME` (subtitle-embedded videos and
extracted audio under `derived/`, bulk-export ZIPs under `bulk/`) is a duplicate re-created on
demand, so a lifecycle rule can expire that bucket wholesale without a rule that could ever
match an original. Both buckets are created on first use if missing.

Set `CACHE_BUCKET_NAME` whenever a bucket named `processed-videos` is not available to the
configured credentials — S3 bucket names are one global namespace, so on native S3 the default
generally is not yours. Getting this wrong is not a boot failure: the backend starts, and bulk
subtitle export, subtitle-embedded video download and the admin media-cache screens fail at
request time instead.

### MinIO (default)

```bash
MINIO_ROOT_USER=minioadmin
MINIO_ROOT_PASSWORD=minioadmin
MINIO_HOST=localhost
MINIO_PORT=9000
MINIO_SECURE=false
MINIO_PUBLIC_URL=  # browser-facing origin for presigned URLs; empty keeps the default /s3 proxy path
```

### Native AWS S3 (`STORAGE_BACKEND=s3`)

```bash
STORAGE_BACKEND=s3
S3_REGION=us-east-1               # falls back to AWS_REGION
S3_ENDPOINT_URL=                  # set for an S3-compatible provider other than AWS; empty resolves to s3.<region>.amazonaws.com
S3_USE_IAM_ROLE=true              # default: AWS credential chain (env / EKS-IRSA web identity / ECS task role / EC2 instance metadata)
AWS_ACCESS_KEY_ID=                # only used when S3_USE_IAM_ROLE=false
AWS_SECRET_ACCESS_KEY=            # only used when S3_USE_IAM_ROLE=false
S3_CONFIGURE_BUCKET_CORS=false    # opt-in: apply a browser-upload CORS policy (boto3; minio-py has no CORS API)
```

`S3_USE_IAM_ROLE=true` (the default) needs no static keys -- credentials come from the standard
AWS provider chain with automatic rotation. Set `S3_USE_IAM_ROLE=false` to sign with static
`AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` instead. The same object storage client (`minio.Minio`)
drives both backends; switching `STORAGE_BACKEND` changes endpoint/credential/addressing
construction, not the call sites.

On S3, quarantining a file does not by itself revoke media URLs already issued for it: they stay
valid for up to `MEDIA_URL_EXPIRE_SECONDS`. See
[Production Deployment](../operations/production-deployment.md#native-aws-s3-backend-alternative-to-minio)
for the bucket policy that enforces revocation and the TTL trade-off. Revocation also needs the
app's identity to hold `s3:GetObjectTagging` and `s3:PutObjectTagging` on the media objects and
`s3:GetBucketPolicy` on the bucket, plus `s3:ListBucket` and `s3:DeleteObject` on the cache bucket
([permissions](../operations/production-deployment.md#permissions-quarantine-needs-on-s3));
startup logs an ERROR naming any it lacks.

```bash
STORAGE_TAG_PROBE_ENABLED=true    # false skips the startup permission probe (a per-boot object under _opentranscribe/probes/); never blocks startup
```

### Presigned URLs and large uploads (both backends)

```bash
STORAGE_PUBLIC_URL=               # backend-agnostic alias for MINIO_PUBLIC_URL; empty keeps the /s3 proxy path on MinIO and leaves native S3 URLs untouched
PRESIGNED_URL_MAX_SECONDS=21600   # 6h default -- a presigned URL cannot outlive the credentials that signed it (IAM-role STS sessions expire well inside 24h)
MULTIPART_THRESHOLD_MB=512        # objects at/above this size use browser-side multipart upload
API_MEDIATED_UPLOAD_ENABLED=true  # false = refuse POST /api/files (file streamed through the API); uploads go browser -> storage only
```

:::note[Disabling the API-mediated upload]
Uploads normally go straight from the browser to object storage over presigned URLs;
`POST /api/files` is only a fallback that streams the whole file through the API process.
With `API_MEDIATED_UPLOAD_ENABLED=false` that route answers 404 before reading the body, the
browser is told (via `/api/system/capabilities`) never to fall back to it, and a failed
presigned attempt is retried on the presigned path instead. Multi-GB uploads are unaffected:
they already use the presigned multipart path. With it enabled (the default), the route's
body is capped at `MAX_UPLOAD_BYTES` while it streams.
:::

:::note[S3 vs MinIO single-PUT ceiling]
MinIO accepts a single-PUT object up to 5 TiB. AWS S3 rejects a single PUT above 5 GiB
(`EntityTooLarge`), so on `STORAGE_BACKEND=s3` an upload above that size always goes through the
multipart path regardless of `MULTIPART_THRESHOLD_MB`.
:::

### GDPR erasure journal

```bash
ERASURE_JOURNAL_BACKEND=file                    # file | object_storage
ERASURE_JOURNAL_OBJECT_PREFIX=gdpr/erasure-journal/  # object_storage only; key prefix in the media bucket
```

Every GDPR erasure request is also written outside the database, so restoring an older dump
cannot silently undo it (the reconciliation sweep re-opens anything the database lost). With
`file` (the default) that journal is `DATA_DIR/gdpr/erasure-journal.jsonl` on the data volume.
Set `object_storage` when containers have **no durable writable volume** — a read-only root
filesystem, or pods whose local disk does not outlive them. Each entry then becomes one object
under the prefix in `MEDIA_BUCKET_NAME` (surrogate keys only, no personal data). Do not point
`DATA_DIR` at an ephemeral volume instead: the journal would vanish with the pod, which is the
failure it exists to prevent. Keep the prefix out of any bucket lifecycle expiration rule.

## Storage Encryption

```bash
# MinIO Server-Side Encryption at Rest (AES-256-GCM)
# Generate with: echo "opentranscribe-key:$(openssl rand -base64 32)"
MINIO_KMS_SECRET_KEY=auto_generated_on_install
MINIO_KMS_AUTO_ENCRYPTION=on  # Default: on (also when unset)
# ALLOW_UNENCRYPTED_OBJECT_STORE=true  # deliberate opt-out, with MINIO_KMS_AUTO_ENCRYPTION=off

# API Key Encryption (for LLM keys stored in database)
ENCRYPTION_KEY=auto_generated_on_install  # NEVER change after first use
```

## Database

```bash
POSTGRES_HOST=postgres
POSTGRES_PORT=5176
POSTGRES_USER=postgres
POSTGRES_PASSWORD=auto_generated_on_install
POSTGRES_DB=opentranscribe
POSTGRES_SSLMODE=prefer  # disable/allow/prefer/require/verify-ca/verify-full

# Optional audit-record protection: an unprivileged runtime role (see Operations > Audit record integrity)
POSTGRES_APP_USER=                # blank = single role (default)
POSTGRES_APP_PASSWORD=
POSTGRES_APP_ROLE_PROVISION=true  # false when the role is created outside the app
MIGRATION_DATABASE_URL=           # owner connection string; blank = built from POSTGRES_USER
```

Database initialization is handled entirely by Alembic migrations on backend startup. No external SQL init file is needed.

### API connection pool and threadpool

```bash
DB_POOL_SIZE=15          # per API process (UVICORN_WORKERS=2, so 30 connections in all)
DB_MAX_OVERFLOW=15       # extra connections above the pool under load
API_THREADPOOL_SIZE=0    # 0 = derived, see below
DB_POOL_TIMEOUT_SECONDS=5        # wait for a connection before answering 503 (SQLAlchemy: 30)
DB_STATEMENT_TIMEOUT_MS=30000    # Postgres statement_timeout, API process only (0 = off)
REQUEST_DEADLINE_SECONDS=55      # database work one request may do before 503 (0 = off)
DB_OVERLOAD_RETRY_AFTER_SECONDS=2  # Retry-After on the overload 503
READINESS_CACHE_SECONDS=2        # /health/ready serves its last snapshot this long (0 = probe every call)
UVICORN_LIMIT_CONCURRENCY=512    # open connections per API process before 503 (0 = none)
CHAT_THREADPOOL_SIZE=0           # chat's own worker threads; 0 = a quarter of the DB pool, min 4
```

A chat reply streams from the model with no thread held (the provider stream is asynchronous).
Chat's blocking steps (retrieval, masking, saving the answer, a Bedrock stream) run on their own
`CHAT_THREADPOOL_SIZE` threads, so however many chats are open they never take the threads the
rest of the API runs on.

The API runs synchronous handlers, synchronous dependencies and `run_in_threadpool` calls on
one thread pool. A request takes a pooled database connection for its authentication checks and
returns it as soon as those are decided; the handler then takes one for its own queries and holds
it until the response is sent, including while it waits for a thread for its next step. With `C`
connections (`DB_POOL_SIZE + DB_MAX_OVERFLOW`) and `T` threads, a burst of `C + T` or more
concurrent requests can leave every connection with a request waiting for a thread and every
thread with a request waiting for a connection, until the pool timeout (`DB_POOL_TIMEOUT_SECONDS`,
5 s) answers the waiters 503. A long wait only holds a thread and a socket, so it is kept short.

The sizing rule is `UVICORN_LIMIT_CONCURRENCY < C + T`. uvicorn answers 503 once that many
connections are open, so no more requests than that can be in flight and the stall above cannot
happen: overload is refused instead. uvicorn counts every open connection, WebSockets and SSE
streams included, so the limit is sized for the sockets one process should hold (512) rather than
just under `C + T`, and the default thread count follows it:
`max(40, C, UVICORN_LIMIT_CONCURRENCY - C + 1)`, 483 with the defaults (`C` is 30). Threads are created only
when there is work for them. To hold more open connections, raise `UVICORN_LIMIT_CONCURRENCY`
(threads follow) or run more API processes; for more concurrent database work, raise the pool
(and `PG_MAX_CONNECTIONS`, which must stay above the sum of every service's pool). Setting
`API_THREADPOOL_SIZE` below the pool capacity, or so low that the limit is not below `C + T`,
logs a warning at startup.

The storage (S3/Silo) HTTP connection pool follows the same value: one pool per process, sized
`max(10, API_THREADPOOL_SIZE)` (the derived count when it is `0`), so every API thread can hold a
storage connection without queueing. Change `API_THREADPOOL_SIZE` and the storage pool moves with
it; there is no separate setting.

`DB_STATEMENT_TIMEOUT_MS` is a Postgres `statement_timeout` for the API process's own
connections, set per session when each connection opens (PostgreSQL advises against setting it
server-wide). `docker-compose.yml` sets it to 30000 on the backend service only; its coded default
is 0, so Celery workers, which run long statements by design, have none. A statement that runs
past it is cancelled and the request is answered 503.

`REQUEST_DEADLINE_SECONDS` bounds a whole request rather than one statement: once a request has
run that long, its next database query is refused and the request is answered 503, so work a
client has already abandoned stops holding a connection. The default, 55 s, is under the 60 s most
clients wait. It is not a cancellation (a request computing in Python without querying runs on),
and file uploads, chat replies, streaming downloads and exports, and `/metrics` are exempt
(`backend/app/middleware/request_deadline.py` lists them with the reason for each).

When the database side is overloaded (no pooled connection within `DB_POOL_TIMEOUT_SECONDS`, a
statement past `DB_STATEMENT_TIMEOUT_MS`, or a request past `REQUEST_DEADLINE_SECONDS`) the API
answers **503** with `Retry-After: DB_OVERLOAD_RETRY_AFTER_SECONDS` and the body
`{"detail": "Server busy, try again shortly", "code": "server_busy"}`, logs one warning line per
response (method, route, cause, pool usage; no traceback), and counts it in the Prometheus counter
`api_overload_responses_total{cause}` (`pool_timeout`, `statement_timeout`, `deadline`). A rising
count means the API needs more connections, processes or a cheaper query on the logged route.

Hooks registered by a deployment (for example an upload-limits resolver) run on this thread
pool, never on the event loop, but they run while the request holds a connection: keep them
fast, and put a timeout on any network call they make.

## Worker Concurrency and PostgreSQL Tuning

Advanced knobs for bulk-processing workloads. All are **optional** — the compose
defaults suit a 4–8 GB server with SSD storage, so a normal deployment sets none
of them. They are not listed in `.env.example`, which keeps to what an install
actually needs.

### Celery worker concurrency

| Variable | Default | Worker |
|---|---|---|
| `DOWNLOAD_CONCURRENCY` | 5 | parallel video/URL downloads — raise for bulk imports |
| `DOWNLOAD_MAX_TASKS` | 10 | restart the download worker after N tasks |
| `CPU_WORKER_CONCURRENCY` | 8 | preprocessing, postprocessing, waveforms |
| `CLOUD_ASR_CONCURRENCY` | **16** | concurrent cloud-provider transcriptions |
| `REDACTION_MAX_TASKS` | **200** | restart the redaction worker after N tasks |
| `REDACTION_WORKER_POOL` | `threads` | Celery pool for the redaction worker |
| `NLP_CONCURRENCY` | 4 | summarization, speaker ID, topic extraction |
| `NLP_MAX_TASKS` | 50 | restart the NLP worker after N tasks |
| `WORKER_DB_POOL_SIZE` | 2 | SQLAlchemy pool of each worker PROCESS (a prefork worker's every child has its own) |
| `WORKER_DB_MAX_OVERFLOW` | 0 | pool overflow of each prefork worker process and of beat |
| `THREADED_WORKER_DB_MAX_OVERFLOW` | 3 | pool overflow of the threads-pool workers (GPU workers, redaction), whose task threads share one pool |

GPU worker settings are documented separately under **GPU Configuration** above —
note in particular that `GPU_MAX_TASKS` is **ignored** on the default `threads`
pool, because `--max-tasks-per-child` is a prefork-only feature.

### PostgreSQL

These override the values compose passes to the Postgres container.

| Variable | Default | Guidance |
|---|---|---|
| `PG_SHARED_BUFFERS` | `256MB` | ~25% of available RAM |
| `PG_EFFECTIVE_CACHE_SIZE` | `1GB` | ~75% of RAM, as an OS-cache estimate |
| `PG_WORK_MEM` | `16MB` | per sort/hash operation |
| `PG_MAINTENANCE_WORK_MEM` | `128MB` | `VACUUM`, `CREATE INDEX` |
| `PG_RANDOM_PAGE_COST` | `1.1` | `1.1` for SSD, `4.0` for spinning disk |
| `PG_EFFECTIVE_IO_CONCURRENCY` | `200` | `200` for SSD, `2` for HDD |
| `PG_MAX_CONNECTIONS` | `200` | maximum client connections |

### Auto-constructed values — do not set these

Some variables are **derived** and setting them by hand has no effect or breaks
the deployment:

- `DATABASE_URL` — built by the backend from the individual `POSTGRES_*` settings.
- `CELERY_BROKER_URL` / `CELERY_RESULT_BACKEND` — built from `REDIS_HOST`,
  `REDIS_PORT` and `REDIS_PASSWORD`.
- `POSTGRES_HOST`, `MINIO_HOST`, `REDIS_HOST`, `OPENSEARCH_HOST` inside
  containers — compose hardcodes the service DNS names. The values in `.env` only
  affect host-side tools such as pytest.

## GPU Configuration

```bash
TORCH_DEVICE=auto  # or: cuda, mps, cpu
USE_GPU=auto  # or: true, false
GPU_DEVICE_ID=0  # Which GPU (0, 1, 2, etc.)
COMPUTE_TYPE=auto  # or: float16, float32, int8
BATCH_SIZE=auto  # or: 8, 16, 32
```

## GPU Concurrent Processing

```bash
# GPU Concurrent Model Sharing (multiple Celery threads share one model copy)
GPU_CONCURRENT_REQUESTS=1  # default 1; "auto" = min(VRAM-based, host-memory-based): (total VRAM - 7000 MB) // 4000 MB per task, capped at 12
GPU_WORKER_POOL=threads    # Default: threads. Use "prefork" only for legacy single-threaded setups

# Model preloading gate: set to true only on GPU workers to prevent CPU workers
# from initializing CUDA contexts and causing memory leaks (default: false)
PRELOAD_GPU_MODELS=false   # Set true in GPU worker compose service only

# GPU Worker Max Tasks (restart after N tasks for memory safety)
GPU_MAX_TASKS=100000       # Default: effectively never restart
GPU_DEFAULT_BATCH_SIZE=auto  # Batch size for the GPU workers (default: auto-detected)

# VRAM Profiling (temporary diagnostic tool)
ENABLE_VRAM_PROFILING=false  # Captures per-step GPU memory usage and timing data

# Host-memory admission (GPU threads workers): concurrent GPU tasks are capped at
# min(--concurrency, (memory budget - GPU_HOST_BASELINE_MB) // GPU_PER_TASK_HOST_MB)
GPU_HOST_MEMORY_ADMISSION=true  # Default: true. false = log the decision but do not enforce it
GPU_HOST_BASELINE_MB=2560       # Default: 2560 — RAM the worker holds before any task runs
GPU_PER_TASK_HOST_MB=2048       # Default: 2048 — RAM per concurrent task (4096+ for multi-hour files)
```

Each GPU task holds whole decoded audio in host memory, so on small hosts RAM, not VRAM, limits
how many can run at once: in a load test, 16 GB hosts were OOM-killed at 8 concurrent tasks and
ran at 6, while 32 GB hosts ran 12. At startup a GPU worker reads its memory budget (the
container's cgroup limit, else `MemTotal`), logs `GPU task admission by host memory: ...` with
the result, and admits at most that many tasks at once; the rest wait (up to
`GPU_VRAM_ADMISSION_TIMEOUT_S`, then they are requeued). With the defaults a 16 GiB budget admits
6 and a 32 GiB budget 14. If the cap is below `--concurrency`, set `--concurrency` (and
`GPU_CONCURRENT_REQUESTS`) to it, so the extra messages go to other workers instead of waiting.
With `WORKER_METRICS_PORT` set, the decision is exported as `gpu_worker_concurrency_configured`,
`gpu_worker_concurrency_host_memory_cap` and `gpu_worker_concurrency_effective`.

## Multi-GPU Scaling

```bash
GPU_SCALE_ENABLED=false       # does NOT enable scaling: only `./opentr.sh start ... --gpu-scale` does (see Multi-GPU Scaling)
GPU_SCALE_DEVICE_ID=2
GPU_SCALE_WORKERS=4           # unset follows DIAR_NATIVE_MAX_INFLIGHT (default 2); raise both together
GPU_SCALE_DEFAULT_WORKER=1   # 1 keeps the default single-GPU worker running next to the scaled ones (.env.example ships 1; compose default when unset: 0)
GPU_SCALE_POOL=threads        # celery --pool for the scaled worker
GPU_SCALE_MAX_TASKS=500       # Restart scaled worker after N tasks (memory safety)
```

## Model & Caching

Configure AI models, caching behavior, and model discovery.

```bash
# Whisper Transcription Models
WHISPER_MODEL=large-v3-turbo  # or: large-v3, large-v2, medium, small, base, tiny

# PyAnnote Speaker Diarization — DIARIZATION_MODEL is fixed; there is no runtime version toggle
DIARIZATION_MODEL=pyannote/speaker-diarization-community-1
MIN_SPEAKERS=1
MAX_SPEAKERS=20

# Model Caching & Storage
MODEL_CACHE_DIR=./models
HUGGINGFACE_TOKEN=hf_your_token_here
```

`HUGGINGFACE_TOKEN` is the fallback. A super admin can also save the token in **Settings >
Speaker Identification > Speaker Engine** (stored encrypted, applied at the next model load
with no restart); a token saved there takes precedence over this variable.

### Transcription Performance Options

```bash
# Whisper beam_size: lower = faster but slightly less accurate (default: 5)
# Set to 1 for greedy decoding, the fastest and least accurate setting
WHISPER_BEAM_SIZE=5

# Whisper compute_type: quantization for faster inference
# Default: auto-detected from the GPU: int8_float16 on compute capability 7.5+ (Turing and
# newer), float16 on 7.0 (Volta), float32 below that, int8 on CPU.
# Options: float16, int8_float16, int8, float32. Detection: Performance Tuning.
WHISPER_COMPUTE_TYPE=float16
```

### Model Recommendations

| Use Case | Model | Notes |
|----------|-------|-------|
| English (primary) | `large-v3-turbo` | Much faster than `large-v3`, excellent English accuracy |
| Multilingual | `large-v3` | Best accuracy for 100+ languages |
| Translation to English | `large-v3` | Turbo cannot translate |
| Speed-critical | `large-v3-turbo` | Recommended for most use cases |
| Maximum accuracy | `large-v3` | Slower but best overall |

### Whisper Model VRAM Requirements

Peak device VRAM measured on an RTX A6000 by batch size (`docs/whisper-vram-profile/`, int8_float16, models plus the production baseline loaded). `large-v3` and `large-v2` have not been profiled separately and are sized with the `large-v3-turbo` figures here; `tiny` and `base` have not been profiled. The auto batch size is derived from these peaks, see [Performance Tuning](../operations/performance-tuning.md#batch-size-tuning).

| Model | Batch 2 | Batch 4 | Batch 8 | Batch 16 |
|-------|---------|---------|---------|----------|
| `small` | 2.9 GB | 3.2 GB | 3.8 GB | 4.9 GB |
| `medium` | 3.8 GB | 4.2 GB | 5.0 GB | 6.9 GB |
| `large-v3-turbo` | 3.9 GB | 4.3 GB | 5.3 GB | 7.1 GB |

## Speaker Diarization & Voiceprint Embeddings

Configure speaker diarization and voice fingerprinting for speaker identification and tracking.
The diarization pipeline is fixed to `DIARIZATION_MODEL=pyannote/speaker-diarization-community-1` (see
[Model & Caching](#model--caching)); "v4" below is the `pyannote.audio` 4.x model generation the app uses, not a selectable value. See
[HuggingFace Token Setup](../installation/huggingface-setup.md) for what to accept on
HuggingFace, and [Native Diarization Engine](#native-diarization-engine-diar-native) below for
which process actually runs the pipeline.

```bash
# Speaker Detection Ranges
MIN_SPEAKERS=1         # Minimum speakers to detect
MAX_SPEAKERS=20        # Maximum speakers to detect (no hard limit, can increase for large events)
NUM_SPEAKERS=          # Force an exact speaker count, overriding MIN/MAX_SPEAKERS; empty uses the range

# Where v4 (256-dim) voiceprints are computed. Default true: they come from the
# diarizer's own centroids, or from the diar-native sidecar when a separate
# extraction is needed — both run the same WeSpeaker ResNet34-LM weights the
# in-process model does, so this is a deployment choice, not an accuracy one.
# Set false to force the in-process PyAnnote model (the escape hatch; costs a
# 40-60s model load and ~500MB VRAM per worker). v3 (512-dim) installs always use
# the in-process model — `pyannote/embedding` is a different network that the
# sidecar does not serve.
USE_NATIVE_SPEAKER_EMBEDDINGS=true

MODEL_CACHE_DIR=./models
```

### Whether speakers are detected: a user setting, not `ENABLE_DIARIZATION`

This is a per-user setting, not an environment variable: **Settings → Speaker Identification →
Speaker Detection** (Automatic by default, or this server, the pyannote.ai cloud service, or Off).
It can also be skipped per file through the upload API (`disable_diarization`). To run without
speaker detection, choose **Off**.

### Speaker Detection Use Cases

| Event Type | Speakers | Recommended MAX_SPEAKERS | Notes |
|-----------|----------|-------------------------|-------|
| Small meetings | 2-5 | 20 (default) | Works well with default |
| Medium meetings | 5-15 | 20 (default) | Works well with default |
| Large conferences | 15-30 | 30-40 | Increase MAX_SPEAKERS |
| Very large events | 30-50+ | 50-100 | No hard limit |

### Model preloading

To load a GPU worker's model at container start rather than on its first task, set `PRELOAD_GPU_MODELS=true` on that worker's compose service (see [GPU Concurrent Processing](#gpu-concurrent-processing)).

## Native Diarization Engine (diar-native)

`ENGINE_DIARIZER_BACKEND` selects which engine detects speakers when they are detected on
this server — `native` (the coded default) routes to the `diar-native` sidecar, `pyannote`
routes to the in-process PyAnnote fork. It is an admin setting: the `engine.diarizer_backend`
database setting wins over the variable, users see the engine read-only and choose only
*where* speakers are detected. With `native`, a sidecar that is not running or fails falls back
to in-process PyAnnote. The minimum/maximum speaker count is honoured only by the `pyannote`
engine; the native engine counts speakers itself and ignores the hints. On a lite deployment
neither engine is used for speaker detection. This is a **different axis** from `ASR_PROVIDER`/diarization-source
above: it only decides which *engine* runs once diarization is already happening locally. See
[Speaker Diarization → Native Diarization Engine](../features/speaker-diarization.md#native-diarization-engine-new-in-v050)
for what the sidecar does and how its weights get provisioned; this section is only the
variable reference. Defaults below come from `.env.example`'s "GPU AND TRANSCRIPTION" block and
`docker-compose.diar-native.yml` — not invented here.

```bash
# Engine selection. SystemSettings `engine.diarizer_backend` (Settings → Speaker Identification → Speaker Engine) wins over
# this; both are re-read on every diarization call, so neither needs a worker restart.
ENGINE_DIARIZER_BACKEND=native   # native (default) | pyannote
# Strict mode: fail a diarization task when the sidecar cannot serve, never fall back to
# in-process PyAnnote. DB setting `engine.diarizer_require_sidecar` ("Require Diarization
# Sidecar" in Settings) wins over this. Recommended for production.
#ENGINE_DIARIZER_REQUIRE_SIDECAR=false

# Worker -> sidecar HTTP client (backend/app/transcription/diarizer_native.py)
DIAR_NATIVE_URL=http://diar-native:8701
DIAR_NATIVE_SHARED_DIR=/scratch/opentranscribe/diar
DIAR_NATIVE_TIMEOUT_S=1800
DIAR_NATIVE_GENDER=1             # ask the sidecar for gender in the same pass

# The diar-server process itself (docker-compose.diar-native.yml / -gpu.yml)
#DIAR_NATIVE_MODE=               # cuda | mps | cpu -- leave unset; the compose overlay decides
DIAR_NATIVE_MAX_INFLIGHT=2
DIAR_NATIVE_LAZY_SESSIONS=1
#DIAR_NATIVE_GPU=                # defaults to GPU_DEVICE_ID -- never a bare 0
#DIAR_NATIVE_LOG_LEVEL=info
#DIAR_NATIVE_LOG_FORMAT=text     # text | json

# Model export (backend/app/transcription/native_provision.py, FastAPI lifespan)
#DIAR_NATIVE_MODELS_DIR=./models/diar-native   # default: ${MODEL_CACHE_DIR}/diar-native
#DIAR_NATIVE_AUTO_PROVISION=true
#DIAR_NATIVE_MODEL_SET=fast      # fast (default) | small (laptop tier)
#DIAR_NATIVE_PROVISION_TIMEOUT_S=1800
```

### Where each variable is read, and what changing it needs

| Variable | Read by | Takes effect after |
|---|---|---|
| `ENGINE_DIARIZER_BACKEND` | `TranscriptionConfig._resolve_diarizer_backend()`, resolved fresh on every diarization call | nothing to restart — live immediately, and a DB `engine.diarizer_backend` setting overrides it anyway |
| `ENGINE_DIARIZER_REQUIRE_SIDECAR` | `diar_sidecar_status.diarizer_require_sidecar()`, re-read on every diarization call | nothing to restart; the DB `engine.diarizer_require_sidecar` setting overrides it |
| `DIAR_NATIVE_URL`, `DIAR_NATIVE_SHARED_DIR`, `DIAR_NATIVE_TIMEOUT_S`, `DIAR_NATIVE_GENDER` | module-level constants in `diarizer_native.py` (`DIAR_NATIVE_URL`: `diar_sidecar_status.py`), read once when the **celery worker** process imports it | restarting/recreating the celery worker container(s) |
| `DIAR_NATIVE_MODE`, `DIAR_NATIVE_MAX_INFLIGHT`, `DIAR_NATIVE_LAZY_SESSIONS`, `DIAR_NATIVE_GPU`, `DIAR_NATIVE_LOG_LEVEL`, `DIAR_NATIVE_LOG_FORMAT` | the `diar-server` Rust binary, at its own process start | recreating the `diar-native` container only |
| `DIAR_NATIVE_MODELS_DIR` | the compose bind-mount source for both `backend` and `diar-native`, and `native_provision.ensure_native_models` | recreating **both** the `backend` and `diar-native` containers |
| `DIAR_NATIVE_AUTO_PROVISION`, `DIAR_NATIVE_MODEL_SET`, `DIAR_NATIVE_PROVISION_TIMEOUT_S` | `native_provision.py`, read once from the **backend's** FastAPI lifespan at startup | restarting the backend |

### Provisioning is automatic

The backend exports the ONNX/PLDA model set itself on first startup — nothing to run by hand
on a normal install. It needs `HUGGINGFACE_TOKEN` (above) from an account that has also
accepted the terms at
[pyannote/speaker-diarization-community-1](https://huggingface.co/pyannote/speaker-diarization-community-1)
(the gate is per-account and auto-approved; a valid token whose account never accepted the
terms fails identically — HTTP 403). Measured cold: 483,882,939 bytes in 137 seconds on a warm
HuggingFace cache. It's idempotent behind a `diar-provision.json` marker in
`DIAR_NATIVE_MODELS_DIR`, so every startup after the first is a `stat` pass, and the
`diar-native` compose service waits on `depends_on: backend: condition: service_healthy` so it
never starts against an empty `/models` and crash-loops.

A failure here is never fatal to startup — diarization falls back to the in-process PyAnnote
engine, logged, and that is a supported configuration. `./opentranscribe.sh download-models
diar-native` runs the same export outside the backend's lifespan: use it to pre-provision
before first start, to force a re-export, or on a multi-replica deployment where
`DIAR_NATIVE_AUTO_PROVISION=false` hands the export to a dedicated job instead of racing
several backend replicas against the same files.

### CPU vs GPU

`docker-compose.diar-native.yml` is CPU-safe on its own — no GPU device reservation,
`DIAR_MODE` defaults to `cpu`. A second overlay, `docker-compose.diar-native-gpu.yml`, adds the
nvidia device reservation (pinned to `DIAR_NATIVE_GPU`, falling back to `GPU_DEVICE_ID`) and
flips `DIAR_MODE` to `cuda`. Both `opentr.sh` and `opentranscribe.sh` add that second overlay
automatically whenever they've already detected an nvidia runtime for the rest of the stack —
there is no separate flag to set. Idle GPU footprint is ~2.2 GB of warm ONNX Runtime arena once
the sidecar has served a request (measured on `diar-server` 0.3.1; pre-0.3.1 builds held
roughly double that, so re-measure with `nvidia-smi --query-compute-apps` rather than trusting
a fixed number here).

## Deployment Mode

`DEPLOYMENT_MODE=lite` marks a lite (cloud-only) deployment. `docker-compose.lite.yml` sets it
on every backend service, and the installer writes it to `.env` when run with `--lite`. With it
set:

- Transcription on this server is refused; choose a cloud provider. A `local` ASR
  configuration cannot be created or switched to.
- Speaker detection on this server is refused. Speakers come from a cloud transcription model
  that returns them, from the pyannote.ai cloud service, or from another saved provider
  configuration. With a text-only model, "Automatic" is refused instead of falling back to this
  server.
- Voiceprints for cross-file speaker matching are still computed on this server's CPU.

Leave it at `full` for the full image, where local transcription and on-server speaker
detection are available alongside cloud providers. Which image each variant runs, and what it
can do, is on [Deployment Variants](../installation/deployment-variants.md).

`FORCE_CPU_MODE=true` keeps a full install off the GPU even when one is present: `opentr.sh`
and `opentranscribe.sh` skip GPU detection and the GPU overlays, and Settings → System
Statistics shows the CPU-only advisory. The installer writes it when run with `--cpu` (or
`OPENTRANSCRIBE_FORCE_CPU=1`). It does not turn speaker detection off; see
[Whether speakers are detected](#whether-speakers-are-detected-a-user-setting-not-enable_diarization).

```bash
DEPLOYMENT_MODE=full  # full (local GPU + optional cloud) or lite (cloud-only, no GPU)
FORCE_CPU_MODE=false  # true = never use the GPU, even when one is present
# BACKEND_LITE_IMAGE=davidamacey/opentranscribe-backend-lite:latest
# ^ leave commented out: docker-compose.lite.yml derives it from OT_IMAGE_TAG when unset,
# which is what lets `update --version` / `--rollback` pin/upgrade/roll back a lite install.
# Setting it overrides that pinning permanently.
```

## Cloud ASR Providers

:::tip[Configure these in the UI]
Each user sets their own ASR provider and API key in **Settings → Transcription → Provider & Model**,
stored encrypted in the database. The variables below are only the
**deployment-wide fallback** for users who have set nothing, and for a zero-touch
provisioned install. They are not listed in `.env.example` for that reason.
:::

`ASR_PROVIDER` selects the default engine: `local` (the bundled WhisperX on this server;
fastest on a GPU, also runs on CPU, and refused on a lite deployment) or one of the cloud
providers below.

:::note[The OpenAI default model returns no timestamps]
`OPENAI_ASR_MODEL` defaults to `gpt-4o-transcribe`, which returns text with no timestamps, so
speaker detection is refused with it (choose Off for speaker detection, or use `whisper-1` or
`gpt-4o-transcribe-diarize`). Which models return speakers and timestamps:
[Deployment Variants](../installation/deployment-variants.md#which-cloud-providers-return-speakers).
:::

| Provider | `ASR_PROVIDER` | Variables |
|---|---|---|
| Deepgram | `deepgram` | `DEEPGRAM_API_KEY`, `DEEPGRAM_MODEL` (default `nova-3`) |
| AssemblyAI | `assemblyai` | `ASSEMBLYAI_API_KEY`, `ASSEMBLYAI_MODEL` (`universal`) |
| OpenAI | `openai` | reuses `OPENAI_API_KEY`; `OPENAI_ASR_MODEL` (`gpt-4o-transcribe`) |
| Google Cloud Speech | `google` | `GOOGLE_CLOUD_CREDENTIALS` (path to the service-account JSON), `GOOGLE_ASR_MODEL` (`chirp-3`) |
| Azure Speech | `azure` | `AZURE_SPEECH_KEY`, `AZURE_SPEECH_REGION` (`eastus`), `AZURE_ASR_MODEL` (`whisper`) |
| Amazon Transcribe | `aws` | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_REGION`, `AWS_ASR_MODEL`, `AWS_TRANSCRIBE_BUCKET` (required), `AWS_TRANSCRIBE_BUCKET_OWNER` (optional) |
| Speechmatics | `speechmatics` | `SPEECHMATICS_API_KEY`, `SPEECHMATICS_MODEL` |
| Gladia | `gladia` | `GLADIA_API_KEY`, `GLADIA_MODEL` |
| pyannote.ai | `pyannote` | `PYANNOTE_API_KEY`, `PYANNOTE_MODEL` (`parakeet`) |

:::warning[AWS variables are shared]
`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and `AWS_REGION` are **not
ASR-specific**. The native S3 storage backend uses them when
`S3_USE_IAM_ROLE=false`, and `BEDROCK_REGION` falls back to `AWS_REGION`.
Changing them affects storage and Bedrock too. They remain in `.env.example` for
that reason.
:::

Amazon Transcribe additionally **requires** `AWS_TRANSCRIBE_BUCKET`: the audio is
uploaded there for Transcribe to read and the result is written back, and both are
deleted after each job. There is **no default**. S3 bucket names are global, so a
guessable name could send your audio to another account's bucket; with the setting
empty, the Test connection button and every AWS job fail immediately with a message
naming it. Use a private bucket in your own account, in `AWS_REGION`. Every S3 call
carries `ExpectedBucketOwner` (your account id, looked up from STS, or
`AWS_TRANSCRIBE_BUCKET_OWNER` when the bucket lives in another account), so S3 refuses
with 403 if the bucket is not owned by the expected account. If the bucket does not
exist, the first job creates it in your account.

The account id comes from an STS `GetCallerIdentity` call, made once per set of credentials
and remembered for an hour. A network with no route to STS (a VPC without an STS endpoint, for
example) cannot make that call: set `AWS_TRANSCRIBE_BUCKET_OWNER` to the 12-digit account id and
it is never made. If STS is unreachable and the setting is empty, AWS jobs fail at once with a
message naming `AWS_TRANSCRIBE_BUCKET_OWNER`; a throttled STS call is retried like any other
AWS throttle.

The bucket is an environment setting, not an admin-UI one, because it is deployment
infrastructure rather than a per-user choice. The credentials you enter in
Settings are used for the S3 calls too, so they must belong to the account that owns the
bucket (or have access to it, with `AWS_TRANSCRIBE_BUCKET_OWNER` set).

Worker concurrency for cloud providers is `CLOUD_ASR_CONCURRENCY` (compose
default **16**), not a per-provider setting.

## LLM Integration

Providers and their variables are tabled under [LLM Providers](#llm-providers). Leave `LLM_PROVIDER` empty for transcription-only mode.

## LLM Providers

:::tip[Configure these in the UI]
Each user configures their own LLM provider, model and API key in
**Settings → LLM Provider Configuration**, encrypted at rest. `LLMService` resolves per-user
settings first and only falls back to the variables below when a user has none —
which is also the path background tasks take. Leave `LLM_PROVIDER` empty for
transcription-only mode with no AI features at all.
:::

| Provider | `LLM_PROVIDER` | Variables |
|---|---|---|
| vLLM (self-hosted) | `vllm` | `VLLM_BASE_URL`, `VLLM_MODEL_NAME`, `VLLM_API_KEY` |
| Ollama (self-hosted) | `ollama` | `OLLAMA_BASE_URL`, `OLLAMA_MODEL_NAME` |
| OpenAI | `openai` | `OPENAI_API_KEY`, `OPENAI_MODEL_NAME`, `OPENAI_BASE_URL` |
| Anthropic | `anthropic` | `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL_NAME`, `ANTHROPIC_BASE_URL` |
| OpenRouter | `openrouter` | `OPENROUTER_API_KEY`, `OPENROUTER_MODEL_NAME`, `OPENROUTER_BASE_URL` |
| Amazon Bedrock | `bedrock` | `BEDROCK_REGION`, `BEDROCK_MODEL_NAME`; credentials come from the AWS chain (no API key variable) |
| Custom (OpenAI-compatible) | `custom` | user-config only; never resolved from env |

### Self-hosted models need the SSRF guard opened

`LLM_ALLOW_PRIVATE_ENDPOINTS` defaults to **`false`**, which makes the backend
refuse to call private, loopback, link-local or cloud-metadata addresses. That is
correct for a cloud deployment and **blocks a local vLLM or Ollama entirely** —
the symptom is an opaque `Health check blocked … Private IP address`.

```bash
LLM_ALLOW_PRIVATE_ENDPOINTS=true   # required for local vLLM / Ollama
```

:::danger[Keep it false on multi-tenant deployments]
With it on, any user can point a "test connection" at internal services or cloud
instance metadata. Only enable it where you control who can register.
:::

### Bedrock uses the AWS credential chain

There is deliberately no Bedrock API key. boto3 resolves credentials from the
standard chain (instance role, task role, shared profile, environment), so a
deployment on EC2/ECS/EKS provisions no secret at all. Required IAM actions:
`bedrock:InvokeModelWithResponseStream` (chat) and `bedrock:InvokeModel`
(summaries). `BEDROCK_REGION` falls back to `AWS_REGION` / `AWS_DEFAULT_REGION`.

### Context window

`max_tokens` is a **UI setting**, not an environment variable
(**Settings → LLM Provider Configuration → Max Tokens**). It still defaults to **8192**, but a
**Discover context window** probe (beside Test Connection) now measures the
model's real maximum instead of making you trust that default: for **vLLM** it
reads `max_model_len` off `GET /v1/models`, for **Ollama** it reads the model's
`context_length` off `POST /api/show`. Both are metadata-only calls — no
generation, no user content — and run only when you click the button, never on
a schedule. Every other provider (Anthropic, OpenRouter, Bedrock, `custom`)
reports as unsupported and your configured value stands unchanged. The probe
never guesses upward — a stale or wrong measurement fails closed to "unknown"
rather than raising your configured limit for you — so `max_tokens` still needs
to be raised by hand to match what the probe reports; leaving it at 8192 still
truncates long transcripts, the probe just makes that visible instead of
silent.

## OpenSearch Neural Search

Configure neural search capabilities for semantic search across transcriptions.

```bash
# Enable/Disable Neural Search (falls back to keyword-only when false)
OPENSEARCH_NEURAL_SEARCH_ENABLED=true

# OpenSearch Connection
OPENSEARCH_HOST=opensearch
OPENSEARCH_PORT=5180          # host-published port; containers talk to opensearch:9200
OPENSEARCH_USER=admin
OPENSEARCH_PASSWORD=your_secure_password

# Embedding model — must be one of the verified models the admin UI offers
OPENSEARCH_NEURAL_MODEL=huggingface/sentence-transformers/all-MiniLM-L6-v2

# JVM heap. Xms must equal Xmx; bootstrap.memory_lock pins it in RAM at startup.
OPENSEARCH_JAVA_OPTS=-Xms4g -Xmx4g
```

### Neural Search Memory Requirements

The embedding model is loaded **by OpenSearch itself and runs on CPU inside the JVM** — it
never touches the GPU, so what it costs is heap, not VRAM.

| Heap | What it runs |
|---|---|
| 1 GB | the default `all-MiniLM-L6-v2` (384-dim) **and** `paraphrase-multilingual-MiniLM-L12-v2` (measured: real cross-lingual inference, despite being 5× the default's size — size does not predict the floor) |
| 2 GB | every English model, including the 768-dim ones |
| 4 GB *(default)* | headroom for indexing bursts and the larger multilingual models |

Enabling multilingual search therefore needs **no heap change**: Settings → Search & Indexing →
pick the multilingual model → **Download & deploy** → Apply (re-embeds every
transcript; measured ~3.2 documents/sec on the OpenSearch CPU node).

Measured floors and the "deployed but not working" failure mode:
[Performance Tuning](../operations/performance-tuning.md#opensearch-heap-what-it-is-actually-for).
The full list of selectable models is in the
[Admin Panel guide](../user-guide/admin-search-and-data.md#embedding-model-selection).

### Search Performance Tuning

```bash
# Collapse optimization: max concurrent group searches (default: 20, 0 = sequential)
SEARCH_COLLAPSE_MAX_CONCURRENT=20

# Bulk batch size: chunks per OpenSearch bulk request (default: 100)
SEARCH_BULK_BATCH_SIZE=100

# Neural ingest batch size: documents per embedding call (default: 5)
SEARCH_NEURAL_BATCH_SIZE=5

# Over-fetch ceiling for the client-side sort of collapsed groups (default: 1000)
SEARCH_MAX_OVERFETCH=1000

# RRF rank constant: lower = more aggressive top-result boosting (default: 30)
SEARCH_RRF_RANK_CONSTANT=30
```

### Chat Reranker Threads

```bash
# Torch intra-op threads used while the chat reranker scores passages: auto or a positive
# integer (default: auto = min(8, half the container CPU budget))
CHAT_RERANKER_TORCH_THREADS=auto
```

The cross-encoder that reranks retrieved passages scores up to 50 passages per chat turn on
the CPU. With torch's own default (one thread per physical core) that oversubscribes a busy or
shared host: on a 48-thread host under load a warm rerank took 7-16 s at 24 threads and
3.4-5.5 s at 4-8. The cap applies to the reranker's scoring call only. Embeddings and output
redaction in the same process keep torch's default.

- **It is a deployment setting, not an admin-panel setting.** Torch fixes the thread count per
  thread the first time it is used, so the value is applied once when the API process starts.
  A change needs a restart. Set it in `.env`, in the container environment, or in the
  environment block of a Kubernetes or Helm values file. The effective value is shown, read
  only, on Settings → System Statistics under AI Models.
- `auto` uses half of the CPU budget of the container (its CPU quota when one is set, else the
  CPUs it may run on), at most 8, at least 1. Set a number to override it, for example a
  larger one on a dedicated many-core host.
- An explicit number always wins. `auto` steps aside when you set `OMP_NUM_THREADS` or
  `TORCH_NUM_THREADS` yourself: then no cap is applied here and torch uses your value.
- A value that is neither `auto` nor a positive integer stops the API at startup.
- At most two reranks run at a time, each at the cap. A third concurrent chat waits for one to
  finish instead of oversubscribing the CPU.

### Index Topology

Shard and replica counts for the `transcript_chunks` index, applied **only when the index is
created** — OpenSearch cannot change a live index's shard count in place, and nothing in this
app deletes and recreates the index just to pick up a new value (that is the destructive
`recreate_index_for_dimension` path, reserved for an embedding-dimension change).

```bash
OPENSEARCH_CHUNKS_INDEX_SHARDS=1     # default -- correct for laptop/home-server (single node)
OPENSEARCH_CHUNKS_INDEX_REPLICAS=0   # default -- correct for laptop/home-server (single node)
```

:::warning[A replica needs a second node to mean anything]
`number_of_replicas` is a *copy count per shard*. On a single-node deployment (laptop, home
server, the bundled `opensearch` container) there is nowhere to place a replica shard, so
setting `OPENSEARCH_CHUNKS_INDEX_REPLICAS` above `0` leaves every replica **UNASSIGNED** and the
index health **yellow** forever -- it is not a safety margin on one node, only cost. Raise it
only on a multi-node domain (see the AWS profile below), where OpenSearch actually has a second
node to place the copy on.
:::

To change topology on an **existing** deployment: set the variable, then create a fresh index at
the new topology (a `--fresh` deployment, or a deliberate reindex-from-scratch) rather than
expecting the running index to pick it up.

### ML Commons Plugin

The OpenSearch ML Commons plugin enables vector embeddings and semantic search:
- **Status**: Automatically detected on OpenSearch startup
- **Configuration**: Database-driven via Admin UI
- **Fallback**: Full-text search if neural search disabled

### AWS OpenSearch Service (SigV4 auth + managed embeddings)

By default OpenSearch is reached with basic auth (username/password), which is what the
bundled OpenSearch container and most self-hosted clusters expect. A managed **Amazon
OpenSearch Service** domain with an IAM access policy instead requires SigV4-signed requests:

```bash
# Authentication mode
OPENSEARCH_AUTH=basic  # basic (default, unchanged) or sigv4

# SigV4 signing -- used only when OPENSEARCH_AUTH=sigv4
OPENSEARCH_AWS_REGION=     # empty falls back to AWS_REGION
OPENSEARCH_AWS_SERVICE=es  # es (managed domain, default) or aoss (OpenSearch Serverless)

# Embedding mode
OPENSEARCH_EMBEDDING_MODE=local  # local (default, unchanged) or managed
OPENSEARCH_NEURAL_MODEL_ID=      # pre-registered ML Commons model id -- used when OPENSEARCH_EMBEDDING_MODE=managed
```

`OPENSEARCH_AUTH=sigv4` signs every OpenSearch client with the AWS credential chain and forces
TLS. `OPENSEARCH_EMBEDDING_MODE=managed` adopts a model the domain already hosts
(`OPENSEARCH_NEURAL_MODEL_ID`) instead of mutating ML Commons cluster settings and registering a
model by URL -- operations a managed AWS domain does not permit and which otherwise make neural
search fail to initialize there.

### The AWS profile

The three seams above compose into one deployment profile: OpenSearch auth, where embeddings
come from, and where objects live. None of them require code changes -- each is an existing env
var -- but they are only tested and supported **together**, not as a pick-and-mix:

```bash
# OpenSearch: a managed Amazon OpenSearch Service domain
OPENSEARCH_HOST=<your-domain>.<region>.es.amazonaws.com
OPENSEARCH_PORT=443
OPENSEARCH_AUTH=sigv4
OPENSEARCH_AWS_REGION=            # empty falls back to AWS_REGION
OPENSEARCH_AWS_SERVICE=es         # aoss for OpenSearch Serverless

# Embeddings: adopt a model the domain already hosts (managed connector), never register one
OPENSEARCH_EMBEDDING_MODE=managed
OPENSEARCH_NEURAL_MODEL_ID=<pre-registered ML Commons model id>

# Object storage: native S3 instead of the bundled MinIO container
STORAGE_BACKEND=s3
S3_REGION=<same region as the domain, to avoid cross-region egress>
S3_USE_IAM_ROLE=true              # IRSA/ECS-task/instance-profile credentials, no static keys

# Index topology: worth a replica once there is a second node to place it on
OPENSEARCH_CHUNKS_INDEX_SHARDS=1
OPENSEARCH_CHUNKS_INDEX_REPLICAS=1
```

What each line implies:

- **`OPENSEARCH_AUTH=sigv4` + `OPENSEARCH_EMBEDDING_MODE=managed` go together.** A managed domain's
  IAM access policy accepts SigV4-signed requests only, and separately does not expose the
  cluster settings the `local` embedding path needs to register a model by `file://` or arbitrary
  URL -- so a managed domain that is reached with `sigv4` but left on `OPENSEARCH_EMBEDDING_MODE=local`
  fails to initialize neural search, not merely runs it inefficiently.
- **`STORAGE_BACKEND=s3` is independent of the OpenSearch two**, but the AWS profile sets all
  three together because a managed OpenSearch domain and a self-hosted MinIO container in the
  same deployment is an unusual, unmeasured combination -- nothing forbids it, nothing has
  exercised it.
- **Replica guidance.** `number_of_replicas` is a per-shard copy count and needs a second data
  node to place the copy on. A managed multi-node AWS domain (the normal shape once you are
  paying for SigV4 auth and a managed embedding connector) is exactly that: set
  `OPENSEARCH_CHUNKS_INDEX_REPLICAS=1` (or higher, per your domain's node count and the
  redundancy you want) for read availability across nodes and resilience to losing one. Do not
  set it above `0` on the single-node laptop/home-server profile -- see the topology warning
  above. Shards stay at the shipped default of `1` unless a corpus is large enough to need
  horizontal partitioning, which is a capacity decision for the operator's own index, not
  something this profile changes for you.
- This is a profile you assemble, not a flag `./opentr.sh` recognizes -- there is no
  `--aws` overlay. Set the variables in `.env` and start normally
  (`./opentr.sh start prod --build`); the seams themselves branch on the values above, not on a
  deployment-type flag.

## Search and Indexing Tuning

Optional knobs for the OpenSearch transcript index. Defaults are correct for a
laptop or single home server; none of these need setting for a normal install.

| Variable | Default | Effect |
|---|---|---|
| `SEARCH_CHUNK_TARGET_WORDS` | 200 | target words per transcript chunk |
| `SEARCH_CHUNK_OVERLAP_WORDS` | 40 | sliding-window overlap between chunks |
| `SEARCH_BULK_BATCH_SIZE` | 100 | chunks per OpenSearch bulk request |
| `SEARCH_NEURAL_BATCH_SIZE` | 5 | documents per embedding call |
| `SEARCH_LARGE_TRANSCRIPT_CHUNKS` | 500 | bulk loads this large disable refresh for the load |
| `REINDEX_PARALLEL_WORKERS` | 4 | parallel reindex workers |
| `SEARCH_COLLAPSE_MAX_CONCURRENT` | 20 | concurrent inner_hits searches; 0 = sequential |
| `SEARCH_MAX_OVERFETCH` | 1000 | over-fetch ceiling before collapse |
| `SEARCH_HYBRID_MIN_SCORE` | 0.005 | minimum hybrid score to return a hit |
| `SEARCH_SEMANTIC_HIGH_CONFIDENCE` | 0.010 | semantic-confidence threshold |
| `SEARCH_SEMANTIC_SUPPRESS_RATIO` | 0.20 | suppression ratio for weak semantic hits |
| `OPENSEARCH_CHUNKS_INDEX_SHARDS` | 1 | applied **only at index creation** |
| `OPENSEARCH_CHUNKS_INDEX_REPLICAS` | 0 | see the warning below |
| `OPENSEARCH_INDEX_TIMEOUT_S` | 60 | read timeout for indexing writes (bulk/index) only; search queries are unaffected |
| `OPENSEARCH_INDEX_TIMEOUT_RETRIES` | 2 | extra in-call attempts after an indexing write times out (writes use fixed ids, so repeats are safe) |
| `SEARCH_INDEX_RETRY_HORIZON_S` | 21600 | how long a failed indexing run keeps retrying before it is marked failed (6 h) |
| `SEARCH_INDEX_RETRY_BASE_DELAY_S` | 30 | first retry delay; doubles each attempt, with jitter |
| `SEARCH_INDEX_RETRY_MAX_DELAY_S` | 600 | cap on a single retry delay |
| `SEARCH_INDEX_SWEEP_BATCH_SIZE` | 25 | files the periodic sweep re-dispatches per run (every ~10 minutes) |
| `SEARCH_INDEX_SWEEP_COOLDOWN_S` | 1800 | minimum time before the sweep dispatches the same file again |
| `SEARCH_INDEX_SWEEP_LOOKBACK_HOURS` | 72 | how far back the sweep looks for completed files with no indexing record |

Failed indexing is retried automatically and shows as pending in the file's task
list while retries remain. Prometheus exposes `search_indexing_failures_total`,
`search_indexing_retries_total` and `search_indexing_files_awaiting_reindex`; alert
if the last stays above zero. The sweep does nothing when `OPENSEARCH_ENABLED=false`.

:::warning[Changing chunk size requires a full reindex]
Chunk boundaries are baked into the index at write time. Changing
`SEARCH_CHUNK_TARGET_WORDS` or `SEARCH_CHUNK_OVERLAP_WORDS` affects only
newly-indexed content until you reindex everything, which leaves a corpus chunked
two different ways in the meantime.
:::

:::warning[Replicas on a single node]
`OPENSEARCH_CHUNKS_INDEX_REPLICAS > 0` on a single-node cluster leaves every
replica shard permanently `UNASSIGNED` and the index status yellow — there is no
second node to place them on. Set it `>= 1` only on a multi-node domain.
:::

### Fusion strategy — measurement knobs, deliberately env-only

`SEARCH_FUSION_STRATEGY`, `SEARCH_RRF_RANK_CONSTANT`, `SEARCH_RRF_WINDOW_SIZE`,
`SEARCH_NORMALIZATION_TECHNIQUE`, `SEARCH_COMBINATION_TECHNIQUE` and
`SEARCH_COMBINATION_WEIGHTS` select how keyword and vector results are fused.

These are **not** DB-backed on purpose: they exist to run A/B measurements, and a
per-request argument is the supported way to use them. RRF remains the default
because a ten-arm sweep over 1,651 queries found no arm that won on both corpora.
See `backend/app/services/search/CLAUDE.md` before changing any of them.

### Relevance arms — measurement knobs, deliberately env-only

`SEARCH_BOOST_TITLE` (default `2`), `SEARCH_BOOST_SPEAKER` (`3`), `SEARCH_SUMMARY_RRF_WEIGHT` (`0`),
`SEARCH_FILE_SCORE_BETA` (`0`), `SEARCH_RECENCY_ENABLED` (`false`), `SEARCH_RECENCY_SCALE_DAYS`
(`180`) and `SEARCH_RECENCY_DECAY` (`0.5`) tune how the Search page ranks files (#1076).

Every default is the current behaviour, so leaving them unset changes nothing. They exist to
run A/B measurements (`scripts/benchmark_rag.py --surface search` has a flag for each) and are
not DB-backed; a measured winner becomes the default in a release rather than a per-install
setting. Weights must be positive, the recency decay strictly between 0 and 1. See
`backend/app/services/search/notes/relevance-arms.md` before changing any of them.

### Speed and limit arms — measurement knobs, deliberately env-only

`SEARCH_HYBRID_PAGINATION_DEPTH` (default `0`, which keeps the fused hybrid window at ten times
the page size) sets the hybrid query's `pagination_depth`, the number of results each of the
keyword and semantic legs contributes per shard before fusion (#1076). `SEARCH_MAX_OVERFETCH`
(above) is the most files one result list can page through; past it the Search page says
"Showing the top N files" instead of capping in silence.

`SEARCH_REQUEST_CACHE` (`true`) sends the shard request cache flag with the facet and match-count
requests; `false` bypasses the cache. `SEARCH_HYBRID_BM25_EXACT_ONLY` (`false`) makes the hybrid
keyword leg search `content.exact` alone, as keyword mode does. `SEARCH_PROFILE` (`false`) logs
OpenSearch's profile of each result-list request beside its wall-clock time.
`SEARCH_EAGER_GLOBAL_ORDINALS` and `SEARCH_HYBRID_DISTINCT_GROUPS` (unset) are index settings the
backend applies to every live transcript index at startup: eager global ordinals on the language
and file-type fields, and OpenSearch 3.10's distinct groups for collapsed hybrid queries. Unset
leaves the index as it is; `true` or `false` makes it match (restart the backend after changing
them).

Every default is the current behaviour. They exist to be measured (`scripts/benchmark_rag.py
--surface search` has a flag for each query-side knob); see
`backend/app/services/search/notes/speed-and-limits.md` before changing any of them.

### Per-variable reference — cloud ASR

Every variable below is the **deployment-wide fallback**. A user who configures a
provider in **Settings → Transcription → Provider & Model** overrides all of it, and their API key is
stored encrypted rather than in a file.

| Variable | Valid values / limits | Default | Description |
|---|---|---|---|
| `ASR_PROVIDER` | `local` \| `deepgram` \| `assemblyai` \| `openai` \| `google` \| `azure` \| `aws` \| `speechmatics` \| `gladia` \| `pyannote` | `local` | Engine used when a user has chosen nothing. `local` uses the bundled WhisperX on this server (fast on a GPU, slow on CPU) and is refused on a lite deployment. |
| `PYANNOTE_API_KEY` | string | *(empty)* | pyannote.ai credential (transcription plus premium speaker detection in one call). |
| `PYANNOTE_MODEL` | `parakeet`, `whisper-large-v3-turbo` | `parakeet` | pyannote.ai transcription model. |
| `DEEPGRAM_API_KEY` | string | *(empty)* | Deepgram credential. Empty disables the provider. |
| `DEEPGRAM_MODEL` | `nova-3`, `nova-2`, `enhanced`, `base` | `nova-3` | Deepgram model id. Older accounts may not have `nova-3`. |
| `ASSEMBLYAI_API_KEY` | string | *(empty)* | AssemblyAI credential. |
| `ASSEMBLYAI_MODEL` | `universal`, `best`, `nano` | `universal` | Model tier. `nano` is cheapest, `best` most accurate. |
| `OPENAI_ASR_MODEL` | `gpt-4o-transcribe`, `gpt-4o-mini-transcribe`, `whisper-1` | `gpt-4o-transcribe` | OpenAI speech model. Uses `OPENAI_API_KEY` — there is no separate ASR key. |
| `GOOGLE_CLOUD_CREDENTIALS` | absolute path | *(empty)* | **Path to a service-account JSON file**, not a key string. Must be readable inside the container. |
| `GOOGLE_ASR_MODEL` | `chirp-3`, `chirp-2`, `latest_long`, `latest_short` | `chirp-3` | Google Speech model. |
| `AZURE_SPEECH_KEY` | string | *(empty)* | Azure Speech subscription key. |
| `AZURE_SPEECH_REGION` | any Azure region id | `eastus` | **Must match the region the key was issued for**, or every request returns 401. |
| `AZURE_ASR_MODEL` | `whisper`, `conversation` | `whisper` | Azure recognition model. |
| `AWS_ASR_MODEL` | `standard`, `medical` | `standard` | Amazon Transcribe tier. |
| `AWS_TRANSCRIBE_BUCKET` | S3 bucket name | *(empty)* | **Required for the AWS provider; no default.** Private bucket you own, in `AWS_REGION`, used for the temporary audio and result (deleted after each job). Created on first use if missing. |
| `AWS_TRANSCRIBE_BUCKET_OWNER` | 12-digit AWS account id | *(empty)* | Account that must own the bucket (`ExpectedBucketOwner`). Empty means the caller's own account, looked up from STS. Set it for a bucket in another account, and wherever STS is not reachable (a VPC with no STS endpoint). |
| `SPEECHMATICS_API_KEY` | string | *(empty)* | Speechmatics credential. |
| `SPEECHMATICS_MODEL` | `standard`, `enhanced` | `standard` | Operating point. `enhanced` is slower and more accurate. |
| `GLADIA_API_KEY` | string | *(empty)* | Gladia credential. |
| `GLADIA_MODEL` | `standard`, `accurate` | `standard` | Gladia model tier. |

#### Example — Deepgram as the deployment default

```bash
# .env
ASR_PROVIDER=deepgram
DEEPGRAM_API_KEY=your-deepgram-key
DEEPGRAM_MODEL=nova-3
```

#### Example — Amazon Transcribe with an instance role

```bash
# .env — no static keys; the EC2/ECS role supplies credentials
ASR_PROVIDER=aws
AWS_REGION=us-east-1
AWS_TRANSCRIBE_BUCKET=my-transcribe-scratch   # required, no default; your bucket, same region
AWS_ASR_MODEL=standard
```

### Per-variable reference — LLM providers

**Where to set** column legend:

| Marker | Meaning |
|---|---|
| 🖥️ **UI** | Configurable in the admin/user UI. The UI value **wins** — you do not need to set it in `.env` at all. The env var is only a fallback for users who have configured nothing, and for background tasks (which have no user). |
| 📄 **env** | No UI equivalent exists. `.env` is the only way to set it. |

| Variable | Where to set | Valid values / limits | Default | Description |
|---|---|---|---|---|
| `LLM_PROVIDER` | 🖥️ UI | `vllm` \| `openai` \| `ollama` \| `anthropic` \| `bedrock` \| `openrouter` \| `custom` \| *(empty)* | *(empty)* | Fallback provider. **Empty = transcription-only**: no summaries, speaker suggestions or chat. `custom` is user-config only and is never resolved from env. |
| `LLM_ALLOW_PRIVATE_ENDPOINTS` | 📄 env | `true` \| `false` | `false` | SSRF guard. **Must be `true` for a local vLLM/Ollama**, or calls are refused with `Health check blocked … Private IP address`. Keep `false` anywhere untrusted users can register. |
| `VLLM_BASE_URL` | 🖥️ UI | URL ending `/v1` | `http://localhost:8012/v1` | vLLM OpenAI-compatible endpoint. This exact default is treated as *"not configured"*, so an untouched value is ignored rather than dialled. |
| `VLLM_MODEL_NAME` | 🖥️ UI | model name your server reports | *(empty)* | Must match what vLLM serves. `gpt-oss` is treated as a placeholder, not a real model. |
| `VLLM_API_KEY` | 🖥️ UI | string | *(empty)* | Only needed if vLLM was started with `--api-key`. Usually blank locally. |
| `OLLAMA_BASE_URL` | 🖥️ UI | URL | `http://localhost:11434` | ⚠️ Unlike vLLM this has **no** "not configured" sentinel — an untouched default is treated as real and hits the SSRF refusal unless `LLM_ALLOW_PRIVATE_ENDPOINTS=true`. |
| `OLLAMA_MODEL_NAME` | 🖥️ UI | any pulled Ollama tag | `llama2:7b-chat` | ⚠️ The coded default is **stale** (Llama 2, 2023). Use a current tag such as `llama3.1:8b`, and pull it first: `ollama pull llama3.1:8b`. |
| `OPENAI_API_KEY` | 🖥️ UI | `sk-…` | *(empty)* | OpenAI credential, shared with the OpenAI ASR provider. |
| `OPENAI_MODEL_NAME` | 🖥️ UI | any OpenAI chat model | `gpt-4o-mini` | Model used for summaries and speaker suggestions. |
| `OPENAI_BASE_URL` | 🖥️ UI | URL | `https://api.openai.com/v1` | Override for an OpenAI-compatible gateway. |
| `ANTHROPIC_API_KEY` | 🖥️ UI | `sk-ant-…` | *(empty)* | Anthropic credential. |
| `ANTHROPIC_MODEL_NAME` | 🖥️ UI | any Claude model id | `claude-haiku-4-5` | Anthropic model. |
| `ANTHROPIC_BASE_URL` | 🖥️ UI | URL | `https://api.anthropic.com` | Override for a proxy or gateway. |
| `OPENROUTER_API_KEY` | 🖥️ UI | `sk-or-…` | *(empty)* | OpenRouter credential. |
| `OPENROUTER_MODEL_NAME` | 🖥️ UI | `vendor/model` slug | `anthropic/claude-haiku-4.5` | Note the `vendor/model` form — a bare model name will not resolve. |
| `OPENROUTER_BASE_URL` | 🖥️ UI | URL | `https://openrouter.ai/api/v1` | OpenRouter endpoint. |
| `BEDROCK_REGION` | 📄 env | AWS region id | *(empty)* | The server's own region for Bedrock; falls back to `AWS_REGION` / `AWS_DEFAULT_REGION`. A Bedrock configuration made in the UI can set its own region and AWS access key (stored encrypted, write-only); with no key entered, boto3 uses the server's standard credential chain. `BEDROCK_MODEL_NAME` is the model for the environment-selected provider only. |
| *max tokens / context window* | 🖥️ **UI only** | 512 – 2,000,000 | 8192 | **There is no env var.** Set it at Settings → LLM Provider Configuration → Max Tokens. A **Discover context window** probe (vLLM/Ollama only) can measure the model's real maximum for comparison, but never raises this value for you — leaving it at 8192 still silently truncates long transcripts. |

#### Example — local Ollama on the same host

```bash
# .env
LLM_PROVIDER=ollama
LLM_ALLOW_PRIVATE_ENDPOINTS=true      # REQUIRED, or every call is refused
OLLAMA_BASE_URL=http://host.docker.internal:11434
OLLAMA_MODEL_NAME=llama3.1:8b         # run: ollama pull llama3.1:8b
```

#### Example — cloud provider for a hosted deployment

```bash
# .env
LLM_PROVIDER=anthropic
LLM_ALLOW_PRIVATE_ENDPOINTS=false     # keep the SSRF guard on
ANTHROPIC_API_KEY=sk-ant-your-key
ANTHROPIC_MODEL_NAME=claude-haiku-4-5
```

:::note[Setting these is optional]
None of the above is required. A deployment with `LLM_PROVIDER` empty and
`ASR_PROVIDER=local` transcribes normally with no cloud account at all — which is
the default self-hosted configuration.
:::

## Worker Concurrency Tuning

The concurrency variables are tabled under [Worker Concurrency and PostgreSQL Tuning](#worker-concurrency-and-postgresql-tuning).

### Speaker attribute (gender) detection memory

Gender detection runs a wav2vec2 model on the CPU worker. Its memory grows with the length of
the clip it is given. Each detection costs about 0.7 GB for the model plus about 0.4 GB of
working memory at the default clip cap, and every CPU worker process shares one container
memory limit. Two settings bound it:

```bash
# Longest clip (seconds, taken from the middle of a speaking turn) the model is given
SPEAKER_ATTRIBUTE_MAX_CLIP_SECONDS=20   # Default: 20 (minimum 2)
# Detections allowed at once per worker host/container; extra ones re-queue themselves
SPEAKER_ATTRIBUTE_MAX_CONCURRENCY=2     # Default: 2 (0 = unbounded)
```

A CPU worker also unloads the model after each detection, so idle worker processes don't each
keep their own copy.

## Task Recovery

A periodic health check (every 10 minutes) and a startup recovery pass reclaim work whose worker
died. They never fail, or dispatch a second copy of, a transcription that is only **waiting** for
a worker — for example while GPU workers are scaled to zero, paused, or behind a long backlog.

Each transcription run carries two markers in Redis:

- a **queued** marker, set when the pipeline is published and whenever a stage hands the run back
  to the queue;
- a **lease** (heartbeat), refreshed by a worker while it is executing a stage, which also records
  which broker message holds it.

A run is treated as dead only when it has neither — its worker stopped heartbeating, or its
message is gone from the queue. When recovery does retry a file, it cancels the old run, and a
stage that picks up a run which has since been replaced exits without doing any work. If Redis
cannot be read, recovery leaves transcriptions alone.

### When a worker dies mid-transcription

A worker killed while it holds a stage (out of memory, SIGKILL at the end of a container's stop
grace period, node loss, container restart) used to leave that stage's message in the broker's
*unacked* set until the 6 h visibility timeout, and recovery then marked the file **failed**. Now
an **orphan reaper** runs every minute:

- If the stage's message is still in the broker, it is put back at the **head** of its queue (so
  the file keeps its place ahead of newer submissions) and removed from the unacked set, so it is
  never redelivered as a duplicate later. The file stays in processing throughout.
- If the message is gone too (a cold shutdown's cancel drops it on Redis), a replacement run is
  dispatched at retry priority.

A worker loss is noticed within one lease TTL plus one sweep — about 2.5 minutes by default.
Infrastructure requeues are counted per file, separately from the admin retry limit, and a file
that keeps killing workers fails with *"interrupted ... after several automatic retries"* once
`TRANSCRIPTION_MAX_INFRA_REQUEUES` is spent.

A stage of a file that is being cancelled is never put back; its delivery is dropped and the
cancellation backstop resolves the file. Every other late-acknowledged task (utility, CPU and
enrichment tasks, and countdown tasks a worker was holding until their time) has no lease, so
the reaper puts it back once no live worker has reported holding it for
`BROKER_ORPHAN_UNTRACKED_STALE_SECONDS` after delivery or after its ETA. A task the
worker-loss replay sweep already tracks is left to that sweep.

```bash
TRANSCRIPTION_HEARTBEAT_INTERVAL_SECONDS=15   # Default: 15 — lease refresh
TRANSCRIPTION_HEARTBEAT_TTL_SECONDS=90        # Default: 90 — detection latency for a dead worker
BROKER_ORPHAN_SWEEP_INTERVAL_SECONDS=60       # Default: 60 — how often the reaper runs
BROKER_ORPHAN_STALE_SECONDS=120               # Default: 120 — grace for a delivery not yet started
TRANSCRIPTION_RECLAIM_GRACE_SECONDS=120       # Default: 120 (never below the TTL) — a run this young is never reclaimed
BROKER_ORPHAN_UNTRACKED_STALE_SECONDS=600     # Default: 600 — grace for a non-transcription delivery
BROKER_ORPHAN_MAX_REQUEUES=5                  # Default: 5 — worker losses per non-transcription message
TRANSCRIPTION_MAX_INFRA_REQUEUES=5            # Default: 5 — worker losses per file before it fails
TRANSCRIPTION_INFRA_REQUEUE_ALERT_THRESHOLD=3 # Default: 3 — for the poison-file alert gauge
```

**Keep `CELERY_VISIBILITY_TIMEOUT` at 6 h.** Redis has no per-message lease, so that one value
applies to every late-acknowledged task however long it legitimately runs; lowering it re-runs
live work. Recovery no longer depends on it.

### Failures: permanent vs transient

Every processing failure is sorted into one of two classes:

- **Permanent** — the input is unusable: corrupt or undecodable media, no audio track, no
  speech, an empty or too-short file, an unsupported format, DRM/encrypted content. The file
  fails at once with that reason and is never retried automatically.
- **Transient** — the infrastructure failed (out of memory, a lost connection, a timeout, a
  worker that died) or the cause is unknown. The file is put back in the queue within minutes,
  with exponential backoff and jitter, **ahead of files submitted after it**, until the admin's
  *max retries* setting (Settings → Task Health Monitor) is used up. Only then does it fail, with a
  reason that says it was interrupted and retried.

Celery's own shutdown settings: `CELERY_WORKER_SOFT_SHUTDOWN_TIMEOUT` (default 30) and
`CELERY_WORKER_SOFT_SHUTDOWN_ON_IDLE` (default true) apply to a **cold** shutdown (SIGQUIT) only;
a plain SIGTERM is a warm shutdown that waits for running tasks without limit, so give worker
containers a stop grace period longer than your longest stage. Prefer the warm shutdown: on the
Redis broker a cold shutdown's cancel acknowledges (drops) the running stage's message, and the
file then waits for the reaper to re-dispatch it.

```bash
# Longest a transcription may wait in the queue before its message is treated as lost
TRANSCRIPTION_QUEUE_MAX_WAIT_SECONDS=604800   # Default: 7 days


# Longest a transcription may RUN, measured from when a worker started it (not from upload)
TASK_MAX_DURATION_TRANSCRIPTION_SECONDS=3600  # Default: 3600
# Budget for other task types, which record their start when they begin running
TASK_MAX_DURATION_DEFAULT_SECONDS=1800        # Default: 1800

# How long a task must go without an update before the health check considers it
TASK_RECOVERY_STALENESS_SECONDS=300           # Default: 300
# ...and before startup recovery considers it orphaned
TASK_RECOVERY_ORPHANED_HOURS=1                # Default: 1
```

An invalid value (non-numeric, or below 1) logs a warning and falls back to the default. The
values are read when a worker starts, so restart the workers after changing them.

### Tasks whose worker dies

When a worker is killed mid-task (out of memory, SIGKILL, node loss), Celery can't hand the
task to another worker. Most tasks are acknowledged as soon as a worker receives them, so the
message is gone. A task that acknowledges late waits in the broker until the visibility
timeout (6 h). So the tasks that are safe to run twice (speaker attributes, speaker
clustering, analytics, waveform, thumbnail, playback rendition, search indexing, file facts,
summary, topics, LLM speaker identification) record themselves while they run and send a
heartbeat. A sweep every two minutes re-sends any whose heartbeat has lapsed, under the same
task id, and gives up (marking the task failed) after a set number of re-sends, so a task
that kills its worker every time can't loop. Transcription is never re-sent this way.

```bash
# Heartbeat refresh interval, and how long a worker may go silent before its tasks are re-sent
TASK_HEARTBEAT_INTERVAL_SECONDS=30   # Default: 30
TASK_HEARTBEAT_TTL_SECONDS=120       # Default: 120 (must exceed the interval)
# How many times one task is re-sent after losing its worker before it is failed
TASK_REPLAY_MAX_ATTEMPTS=2           # Default: 2 (0 = never re-send)
# Records older than this are dropped instead of re-sent
TASK_REPLAY_MAX_AGE_SECONDS=86400    # Default: 86400
```

`MINIO_KMS_AUTO_ENCRYPTION` is `on` unless `.env` sets it, so bundled MinIO needs a valid
`MINIO_KMS_SECRET_KEY` to start. A production deployment refuses to start with it `off` unless
`ALLOW_UNENCRYPTED_OBJECT_STORE=true` is also set. The opt-out is for installs that knowingly keep
objects unencrypted (for example when encryption is provided by the disk or storage layer) and
needs both lines, `MINIO_KMS_AUTO_ENCRYPTION=off` and `ALLOW_UNENCRYPTED_OBJECT_STORE=true`; it
does nothing else. **Back up `MINIO_KMS_SECRET_KEY`**: if it is lost,
every object encrypted with it is permanently unreadable. Development stacks and installs using an
external object store (`STORAGE_BACKEND` other than `minio`) are not checked.

## Flower Monitoring Dashboard

```bash
FLOWER_USER=admin
FLOWER_PASSWORD=auto_generated_on_install
FLOWER_URL_PREFIX=flower  # URL prefix (must match nginx proxy_pass path)
```

`FLOWER_PASSWORD` must be a strong, unique value. A production deployment refuses to start when
it is unset or a known default (`flower`, `changeme`, or a `CHANGE_ME` placeholder). Generate one
with `openssl rand -hex 16`.

Flower provides industry-standard Celery task monitoring with persistent task history, queue visibility, and worker status. Access at `http://localhost:5175/flower` (or via NGINX at `/flower/`).

## Worker Task Metrics

```bash
WORKER_METRICS_PORT=          # Default: unset (off). A TCP port, e.g. 9808, to turn it on
```

Each Celery worker can serve per-task Prometheus metrics at `http://<worker>:<port>/metrics`:

| Metric | Labels | Meaning |
|---|---|---|
| `celery_task_total` | `task`, `outcome` | Tasks that ended in this worker. `outcome` is `success`, `failure`, `retry` or `revoked` |
| `celery_task_runtime_seconds` | `task` | Histogram of run time, start to end, whatever the outcome (buckets 0.5 s to 2 h) |
| `pipeline_stage_duration_seconds` | `stage` | Histogram of one pipeline stage's wall time (buckets 50 ms to 2 h); see Monitoring → Per-stage pipeline timing |
| `pipeline_stage_total` | `stage`, `outcome` | Pipeline stage runs; `outcome` is `success` or `failure` |
| `celery_task_queue_wait_seconds` | `queue`, `task` | Histogram of how long the message waited on the broker before this worker started it, from its publish time (or ETA, if later). Buckets 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300, 600, 1200, 1800, 3600, 7200 s |
| `celery_task_queue_wait_missing_total` | `queue` | Started messages without a publish stamp (published by an older version), so no wait was observed |

- `task` is the registered task name (for example `transcription.gpu_transcribe`). A name the
  worker has not registered is counted as `other`, so the label set is bounded by the task list.
  No file, user or task ids are ever used as labels. `queue` is a configured queue name or
  `other`.
- Queue wait compares the producer's clock with the worker's, and a message redelivered after a
  lost worker keeps its original publish time, so its wait includes the failed attempt. See
  Monitoring → Queue wait, which also covers `celery_queue_oldest_message_age_seconds` (served
  by the backend, not the workers) for work still waiting.
- A task whose worker died and that was put back on its queue is not counted: it has not ended.
  A task that failed because its worker process died is counted as `failure`.
- Unset, empty or invalid means off: nothing is recorded and no port is opened. `.env` is shared by
  every service, but only `celery ... worker` processes read the variable, so the API, beat and
  Flower are unaffected. Each worker container has its own network namespace, so the same port
  works for all of them; the port is not published to the host, so scrape it from the compose
  network (for example `celery-cpu-worker:9808`).
- **Prefork workers.** Tasks run in forked child processes, which cannot share one port. A worker
  with this variable set runs `prometheus_client` in multiprocess mode: every process writes its
  samples to a file in `PROMETHEUS_MULTIPROC_DIR` and the worker's main process serves them all,
  including the counts of children already recycled by `--max-tasks-per-child`. The directory is a
  fresh temporary one by default, emptied at startup and removed at shutdown; set
  `PROMETHEUS_MULTIPROC_DIR` only to choose where it lives (one directory per worker). Threads and
  solo pools (the GPU and redaction workers) use the same mechanism with a single process.
- Because multiprocess mode applies to the whole worker process, other collectors a worker updates
  (for example `db_query_duration_seconds`) are served on the same port.

## File Retention

Admins can set a retention period (delete files older than N days) to support GDPR compliance and storage management. File deletion is audit-logged and controlled exclusively by super admins via Settings → File Retention.

## URL Download Quality Settings

URL downloads (YouTube, TikTok, and the many other sites yt-dlp supports) support configurable quality settings:

```bash
# These are user-level settings stored in the database, configurable via Settings UI.
# Per-download overrides are also available in the URL upload tab.
# Default: "best" for both video and audio (current behavior).
```

Quality options include video resolution selection (best, 4K, 1440p, 1080p, 720p, 480p, 360p), audio-only mode for podcasts, and audio bitrate selection. The yt-dlp format string builder uses a fallback chain: if the requested quality is unavailable, it automatically downloads the next best option. This is designed for bandwidth-conscious users and storage optimization.

## Next Steps

- [Authentication Overview](../authentication/overview.md)
- [GPU Setup](../installation/gpu-setup.md)
- [Multi-GPU Scaling](./multi-gpu-scaling.md)
- [LLM Integration](../features/llm-integration.md)
