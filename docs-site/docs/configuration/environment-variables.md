---
---
{/*GENERATED*/}

# Environment Variables

Deployment variables for the `.env` file in your installation directory. **`.env.example` holds
only the basic set** (secrets, ports, the first administrator, hardware). [Every
variable](#reference-every-variable), with its default, tier and reader, is in the generated table
at the end of this page; the sections above it explain the variables that need judgement.
Authentication methods, NGINX, password policy and mail each have their own page and are linked,
not repeated.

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
| `TRANSCRIPT_IMPORT_MAX_BYTES` | `8388608` (8 MiB) | Largest transcript file the *Import transcript* dialog accepts (SRT, WebVTT, SBV, OpenTranscribe JSON); a larger file is refused with `413`. The default is far above any real caption file and inside the bundled nginx configs' `10m` `/api/` body ceiling; raising it above 9 MiB also needs `client_max_body_size` raised on `/api/imports/transcript`. |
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
bundled, self-hosted Silo container, S3-compatible) is the default and remains fully backward compatible; a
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

### Silo (default)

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
[Production Deployment](../operations/s3-quarantine.md#native-aws-s3-backend-alternative-to-the-bundled-store)
for the bucket policy that enforces revocation and the TTL trade-off. Revocation also needs the
app's identity to hold `s3:GetObjectTagging` and `s3:PutObjectTagging` on the media objects and
`s3:GetBucketPolicy` on the bucket, plus `s3:ListBucket` and `s3:DeleteObject` on the cache bucket
([permissions](../operations/s3-quarantine.md#permissions-quarantine-needs-on-s3));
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

:::note[S3 vs Silo single-PUT ceiling]
The bundled Silo store accepts a single-PUT object up to 5 TiB. AWS S3 rejects a single PUT above 5 GiB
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
# Object store server-side encryption at rest (AES-256-GCM)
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
server-wide). The coded default is 30000 and `docker-compose.yml` does not restate it. Celery
workers and beat, the `python -m app.scripts.*` tools and the migration step run long statements
by design and release it, so only the API process is bounded. A statement that runs past it is
cancelled and the request is answered 503.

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
GPU_DEVICE_ID=0  # Which GPU (0, 1, 2, etc.)
FORCE_CPU_MODE=false  # true keeps a GPU host on the CPU path
```

Precision, batch size and device placement are not settings: the engine reads the card it opens
and picks them (see [Engine](../operations/engine-preview.md)). `TORCH_DEVICE`, `COMPUTE_TYPE`,
`BATCH_SIZE`, `GPU_DEFAULT_BATCH_SIZE`, `WHISPER_COMPUTE_TYPE` and `ENABLE_VRAM_PROFILING` were
read only by the Python ML paths that v0.7.0 removed, and older installers wrote `USE_GPU` and
`USE_NVIDIA_RUNTIME`, which nothing reads; an old `.env` may still carry them, and they do nothing.

## GPU Concurrent Processing

The engine does the GPU work; the Celery `gpu` worker only dispatches engine jobs and waits for
them, so its threads hold no model.

```bash
GPU_CONCURRENT_REQUESTS=1  # Celery threads in the gpu worker, i.e. engine jobs it keeps in flight (default 1)
GPU_WORKER_POOL=threads    # Default: threads. "prefork" is a legacy setting; models reload per task there
GPU_MAX_TASKS=100000       # Restart the worker after N tasks (effectively never by default)
```

How many jobs the engine runs at once on the card is the engine's admission and VRAM budget
(`OT_ENGINE__*`), not these variables. With `WORKER_METRICS_PORT` set, a worker exports per-task
metrics.

## Multi-GPU Scaling

```bash
GPU_SCALE_ENABLED=false       # does NOT enable scaling: only `./opentr.sh start ... --gpu-scale` does (see Multi-GPU Scaling)
GPU_SCALE_DEVICE_ID=2
GPU_SCALE_WORKERS=4           # unset follows OT_ENGINE_MAX_INFLIGHT (default 2); raise both together
GPU_SCALE_DEFAULT_WORKER=1   # 1 keeps the default single-GPU worker running next to the scaled ones (.env.example ships 1; compose default when unset: 0)
GPU_SCALE_POOL=threads        # celery --pool for the scaled worker
GPU_SCALE_MAX_TASKS=500       # Restart scaled worker after N tasks (memory safety)
```

## Model & Caching

Configure AI models, caching behavior, and model discovery.

```bash
# Whisper Transcription Models
WHISPER_MODEL=large-v3-turbo  # the one Whisper model the engine runs; any other is read as large-v3-turbo

# Model Caching & Storage
MODEL_CACHE_DIR=./models
```

No Hugging Face token is needed: every model the engine provisions is ungated.
`HUGGINGFACE_TOKEN` is read only by the optional `deploy/compose/dev/docker-compose.llm-test.yml` (gated vLLM
models) and `deploy/compose/services/docker-compose.embeddings.yml` (TEI) overlays.

### Transcription Performance Options

```bash
# Whisper beam_size: lower = faster but slightly less accurate (default: 5)
# Set to 1 for greedy decoding, the fastest and least accurate setting
WHISPER_BEAM_SIZE=5
```

Precision is chosen by the engine, not an environment variable: Whisper runs in FP16 on the GPU
and FP32 on the CPU, and an administrator can switch an installed model to INT8 in Settings (see
[Model precision](../features/model-precision.md)).

### Model Recommendations

| Use Case | Model | Notes |
|----------|-------|-------|
| English (primary) | `large-v3-turbo` | Much faster than `large-v3`, excellent English accuracy |
| Multilingual | `large-v3` | Best accuracy for 100+ languages |
| Translation to English | `large-v3` | Turbo cannot translate |
| Speed-critical | `large-v3-turbo` | Recommended for most use cases |
| Maximum accuracy | `large-v3` | Slower but best overall |

### Whisper Model VRAM Requirements

The engine leases VRAM per model from one budget; the measured floors per card are in
[Hardware requirements](../installation/hardware-requirements.md#recommended-configuration).

## Speaker Diarization & Voiceprint Embeddings

Configure speaker diarization and voice fingerprinting for speaker identification and tracking.
The diarization pipeline is the engine's implementation of `pyannote/speaker-diarization-community-1` and is not
selectable. The models are ungated, so there is nothing to accept on HuggingFace. There is no speaker-count input:
diarization detects any number of speakers itself. See [Engine](#engine-diarization-and-embeddings) below for
which process runs the pipeline.

```bash
# Take voiceprints from the diarizer's own centroids when they match the index (default true);
# false makes the separate voiceprint stage compute them through the engine's Embed call.
USE_NATIVE_SPEAKER_EMBEDDINGS=true

MODEL_CACHE_DIR=./models
```

### Whether speakers are detected: a user setting, not `ENABLE_DIARIZATION`

This is a per-user setting, not an environment variable: **Settings → Speaker Identification →
Speaker Detection** (Automatic by default, or this server, the pyannote.ai cloud service, or Off).
It can also be skipped per file through the upload API (`disable_diarization`). To run without
speaker detection, choose **Off**.

## Engine (diarization and embeddings)

Speakers detected on this server and voiceprint embeddings are served by the Rust engine
(`ot-engine`, a service in `docker-compose.yml`, in every stack). There is no flag to switch the
engine on or off; if it is missing or not ready, a diarization task fails visibly. See [Engine](../operations/engine-preview.md) for the GPU choice, the internal
secret, the models directory and readiness, and
[Speaker Diarization](../features/speaker-diarization.md) for what it does.

```bash
# Set by docker-compose.yml on the backend and every worker; do not point it elsewhere.
OT_ENGINE_URL=http://ot-engine:8710
OT_ENGINE_MAX_INFLIGHT=2         # also the default GPU_SCALE_WORKERS

# The engine's own settings (see the Engine page)
#ENGINE_GPU_DEVICE_ID=           # defaults to GPU_DEVICE_ID, else 1; never GPU 0
#ENGINE_MODELS_DIR=./models/engine   # default: ${MODEL_CACHE_DIR}/engine
#OT_ENGINE_SECRET_FILE=./secrets/ot_engine_internal_secret   # created by every launcher when missing
#OT_ENGINE_IMAGE=opentranscribe-engine:dev
#OT_ENGINE_GPU_PROFILE=auto
#OT_ENGINE_CPU_PROFILE=server    # desktop: half the cores, lower priority (a laptop or desktop)
#ENGINE_RESERVED_EXTERNAL_MB=
#ENGINE_BUILD_JOBS=8
#OT_FORBIDDEN_GPUS=0
```

The engine models are provisioned once with `./scripts/ops/download-models.sh` (or
`./opentr.sh engine models pull --set <s>` then `models verify --set <s>`), and
`./opentr.sh engine healthcheck --ready` reports whether they are loaded. The internal secret is a
file (32 random bytes as hex, mode 0600), never an environment value.

## Deployment Mode

`DEPLOYMENT_MODE=lite` marks a lite (cloud-only) deployment. `deploy/compose/docker-compose.lite.yml` sets it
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
# ^ leave commented out: deploy/compose/docker-compose.lite.yml derives it from OT_IMAGE_TAG when unset,
# which is what lets `update --version` / `--rollback` pin/upgrade/roll back a lite install.
# Setting it overrides that pinning permanently.
```

## Cloud ASR Providers

:::tip[Configure these in the UI]
Each user sets their own ASR provider and API key in **Settings → Transcription → Cloud providers**,
stored encrypted in the database. The variables below are only the
**deployment-wide fallback** for users who have set nothing, and for a zero-touch
provisioned install. They are not listed in `.env.example` for that reason.
:::

`ASR_PROVIDER` selects the default engine: `local` (the engine on this server;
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
| Groq | `groq` | `GROQ_API_KEY`, `GROQ_MODEL_NAME`, `GROQ_BASE_URL` |
| Google Gemini | `gemini` | `GEMINI_API_KEY` (a paid key), `GEMINI_MODEL_NAME`, `GEMINI_BASE_URL` |
| Google Vertex AI | `vertex` | `VERTEX_PROJECT_ID`, `VERTEX_REGION`, `VERTEX_MODEL_NAME`; credentials come from Google Application Default Credentials (no API key variable) |
| Tinfoil | `tinfoil` | `TINFOIL_API_KEY`, `TINFOIL_MODEL_NAME`, `TINFOIL_BASE_URL` |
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
`context_length` off POST /api/show. Both are metadata-only calls — no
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
[Performance Tuning](../operations/opensearch-tuning.md#opensearch-heap-what-it-is-actually-for).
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

# Object storage: native S3 instead of the bundled Silo container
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
  three together because a managed OpenSearch domain and a self-hosted Silo container in the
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
laptop or single home server; none of these need setting for a normal install. The transcript chunk size and overlap are
not environment variables: set them in Settings, Search, Transcript chunking. An existing
`SEARCH_CHUNK_TARGET_WORDS` or `SEARCH_CHUNK_OVERLAP_WORDS` line is copied into those settings
once, by the v497 migration, and ignored afterwards.

| Variable | Default | Effect |
|---|---|---|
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
run A/B measurements (`scripts/bench/benchmark_rag.py --surface search` has a flag for each) and are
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

Every default is the current behaviour. They exist to be measured (`scripts/bench/benchmark_rag.py
--surface search` has a flag for each query-side knob); see
`backend/app/services/search/notes/speed-and-limits.md` before changing any of them.

### Per-variable reference — cloud ASR

Every variable below is the **deployment-wide fallback**. A user who configures a
provider in **Settings → Transcription → Model** overrides all of it, and their API key is
stored encrypted rather than in a file.

| Variable | Valid values / limits | Default | Description |
|---|---|---|---|
| `ASR_PROVIDER` | `local` \| `deepgram` \| `assemblyai` \| `openai` \| `google` \| `azure` \| `aws` \| `speechmatics` \| `gladia` \| `pyannote` | `local` | Engine used when a user has chosen nothing. `local` uses the engine on this server (fast on a GPU, slow on CPU) and is refused on a lite deployment. |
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
| `LLM_PROVIDER` | 🖥️ UI | `vllm` \| `openai` \| `ollama` \| `anthropic` \| `bedrock` \| `openrouter` \| `groq` \| `gemini` \| `vertex` \| `tinfoil` \| `custom` \| *(empty)* | *(empty)* | Fallback provider. **Empty = transcription-only**: no summaries, speaker suggestions or chat. `custom` is user-config only and is never resolved from env. |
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
| `GROQ_API_KEY` | 🖥️ UI | `gsk_…` | *(empty)* | Groq credential. |
| `GROQ_MODEL_NAME` | 🖥️ UI | any Groq model id | `openai/gpt-oss-120b` | Groq production model, 131,072-token context. |
| `GROQ_BASE_URL` | 🖥️ UI | URL ending `/openai/v1` | `https://api.groq.com/openai/v1` | Groq's OpenAI-compatible endpoint. |
| `GEMINI_API_KEY` | 🖥️ UI | `AIza…` | *(empty)* | Gemini API key. **Must be a paid key**: unpaid-tier prompts may be used by Google and read by reviewers. |
| `GEMINI_MODEL_NAME` | 🖥️ UI | Gemini model id, no `models/` prefix | `gemini-3.8-flash` | Gemini model. |
| `GEMINI_BASE_URL` | 🖥️ UI | URL | `https://generativelanguage.googleapis.com/v1beta/openai/` | Gemini's OpenAI-compatible root. |
| `VERTEX_PROJECT_ID` | 🖥️ UI | Google Cloud project id | *(empty; falls back to `GOOGLE_CLOUD_PROJECT`)* | Required for the Vertex AI fallback. A Vertex configuration made in the UI carries its own project and region. |
| `VERTEX_REGION` | 🖥️ UI | `global` or a region such as `us-central1` | `global` | Where Vertex serves the request. |
| `VERTEX_MODEL_NAME` | 🖥️ UI | `google/<model>` | `google/gemini-3.8-flash` | Note the `google/` prefix. There is no API-key variable: the server signs in with Google Application Default Credentials (`GOOGLE_APPLICATION_CREDENTIALS`, or the attached service account on Google Cloud). Vertex connections can be created, edited and tested only by an admin, because they spend the server's identity. |
| `TINFOIL_API_KEY` | 🖥️ UI | string | *(empty)* | Tinfoil credential. |
| `TINFOIL_MODEL_NAME` | 🖥️ UI | a Tinfoil chat model id | `gpt-oss-120b` | Tinfoil model. |
| `TINFOIL_BASE_URL` | 🖥️ UI | URL | `https://inference.tinfoil.sh/v1` | Point at the local Tinfoil proxy (`http://127.0.0.1:3301/v1`, needs `LLM_ALLOW_PRIVATE_ENDPOINTS=true`) to have the enclave attestation verified; this server does not verify it itself. |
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

### Speaker attribute (gender) detection

Gender is classified by the engine (`Embed` with `request_gender`), which reads the recording
from object storage itself, so the Python workers hold no gender model and need no memory
tuning for it. The clip length (20 seconds, taken from the middle of a speaking turn) and the
number of clips per speaker are the engine's policy. SPEAKER_ATTRIBUTE_MAX_CLIP_SECONDS and
SPEAKER_ATTRIBUTE_MAX_CONCURRENCY are no longer read; remove them from your `.env`.

Task Recovery: see [How task recovery works](../operations/task-recovery.md).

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

{/*BEGIN GENERATED: scripts/build/generate-env-reference.py; do not edit by hand*/}

## Reference: every variable

684 names, generated from the settings classes, the settings registry, the backend's direct environment reads and the compose files.

### Basic: in `.env.example`

Set these at install. The installer writes them.

| Name | Default | Read by |
| --- | --- | --- |
| `BACKUP_HOST_PATH` | `./backups` | compose, scripts |
| `DEPLOYMENT_MODE` | `full` | backend, scripts |
| `ENCRYPTION_KEY` | `this_should_be_changed_in_production_for_api_key_encryption` | backend, scripts |
| `FLOWER_PASSWORD` | `flower` | backend, compose, scripts |
| `FORCE_CPU_MODE` | `False` | backend, scripts |
| `FRONTEND_BIND_HOST` | `0.0.0.0` | compose, scripts |
| `FRONTEND_PORT` | `5173` | compose, scripts |
| `GPU_DEVICE_ID` | `0` | backend, compose, scripts |
| `INITIAL_ADMIN_EMAIL` | `admin@example.com` | backend |
| `INITIAL_ADMIN_PASSWORD` |  | backend |
| `JWT_SECRET_KEY` | `this_should_be_changed_in_production` | backend, scripts |
| `MINIO_KMS_SECRET_KEY` |  | backend, compose |
| `MINIO_ROOT_PASSWORD` | `minioadmin` | backend, compose, scripts |
| `MINIO_ROOT_USER` | `minioadmin` | backend, compose |
| `MODEL_CACHE_DIR` | `./models` | compose, scripts |
| `NGINX_HTTPS_PORT` | `443` | compose, scripts |
| `NGINX_HTTP_PORT` | `80` | compose, scripts |
| `NGINX_SERVER_NAME` |  | scripts |
| `OPENSEARCH_ADMIN_PASSWORD` |  | compose, scripts |
| `OPENSEARCH_JAVA_OPTS` | `-Xms4g -Xmx4g` | compose |
| `OPENSEARCH_PASSWORD` |  | backend, scripts |
| `OT_FOOTPRINT` |  | scripts |
| `OT_IMAGE_TAG` | `latest` | compose, scripts |
| `PASSWORD_POLICY_PROFILE` | `hardened` | backend |
| `POSTGRES_PASSWORD` | `postgres` | backend, compose, scripts |
| `REDIS_PASSWORD` |  | backend, compose, scripts |
| `WHISPER_MODEL` | `large-v3-turbo` | backend, scripts |

### Admin: edited in the UI

Set in the admin settings page named in each row. A value in `.env` is still honoured until an admin saves one (the database, then `.env`, then the default).

| Name | Default | Read by | Admin page |
| --- | --- | --- | --- |
| `ABUSE_CONTACT_EMAIL` |  | backend | `legal` |
| `ACCOUNT_EXPIRATION_ENABLED` | `False` | backend | `users/account-status` |
| `ACCOUNT_INACTIVE_DAYS` | `90` | backend | `users/account-status` |
| `ACCOUNT_LOCKOUT_DURATION_MINUTES` | `15` | backend | `authentication/lockout` |
| `ACCOUNT_LOCKOUT_ENABLED` | `True` | backend | `authentication/lockout` |
| `ACCOUNT_LOCKOUT_MAX_DURATION_MINUTES` | `1440` | backend | `authentication/lockout` |
| `ACCOUNT_LOCKOUT_PROGRESSIVE` | `True` | backend | `authentication/lockout` |
| `ACCOUNT_LOCKOUT_THRESHOLD` | `5` | backend | `authentication/lockout` |
| `ALLOW_OPEN_REGISTRATION` | `True` | backend | `authentication/local` |
| `ANTHROPIC_API_KEY` |  | backend, scripts | `llm` |
| `ANTHROPIC_BASE_URL` | `https://api.anthropic.com` | backend | `llm` |
| `ANTHROPIC_MODEL_NAME` | `claude-haiku-4-5` | backend, scripts | `llm` |
| `ASR_PROVIDER` | `local` | backend | `asr-providers` |
| `ASSEMBLYAI_API_KEY` |  | backend | `asr-providers` |
| `ASSEMBLYAI_MODEL` | `universal` | backend | `asr-providers` |
| `AUDIT_LOG_RETENTION_DAYS` | `0` | backend | `audit-log` |
| `AWS_ASR_MODEL` | `standard` | backend | `asr-providers` |
| `AWS_TRANSCRIBE_BUCKET` |  | backend | `asr-providers` |
| `AWS_TRANSCRIBE_BUCKET_OWNER` |  | backend | `asr-providers` |
| `AZURE_ASR_MODEL` | `whisper` | backend | `asr-providers` |
| `AZURE_SPEECH_KEY` |  | backend | `asr-providers` |
| `AZURE_SPEECH_REGION` | `eastus` | backend | `asr-providers` |
| `BEDROCK_MODEL_NAME` | `anthropic.claude-haiku-4-5-20251001-v1:0` | backend | `llm` |
| `BEDROCK_REGION` |  | backend | `llm` |
| `CONCURRENT_SESSION_POLICY` | `terminate_oldest` | backend | `authentication/session` |
| `DEEPGRAM_API_KEY` |  | backend | `asr-providers` |
| `DEEPGRAM_MODEL` | `nova-3` | backend | `asr-providers` |
| `DERIVED_CACHE_RETENTION_DAYS` | `7` | backend | `cache` |
| `EXTERNAL_SESSION_ABSOLUTE_TIMEOUT_ENFORCED` | `True` | backend | `authentication/session` |
| `GEMINI_API_KEY` |  | backend | `llm` |
| `GEMINI_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta/openai/` | backend | `llm` |
| `GEMINI_MODEL_NAME` | `gemini-3.8-flash` | backend | `llm` |
| `GLADIA_API_BASE_URL` |  | backend | `asr-providers` |
| `GLADIA_API_KEY` |  | backend | `asr-providers` |
| `GLADIA_MODEL` | `standard` | backend | `asr-providers` |
| `GOOGLE_ASR_MODEL` | `chirp-3` | backend | `asr-providers` |
| `GOOGLE_CLOUD_CREDENTIALS` |  | backend | `asr-providers` |
| `GROQ_API_KEY` |  | backend | `llm` |
| `GROQ_BASE_URL` | `https://api.groq.com/openai/v1` | backend | `llm` |
| `GROQ_MODEL_NAME` | `openai/gpt-oss-120b` | backend | `llm` |
| `JWT_ACCESS_TOKEN_EXPIRE_MINUTES` | `60` | backend | `authentication/session` |
| `JWT_REFRESH_TOKEN_EXPIRE_DAYS` | `7` | backend | `authentication/session` |
| `LDAP_ADMIN_GROUPS` |  | backend | `authentication/ldap` |
| `LDAP_ADMIN_USERS` |  | backend | `authentication/ldap` |
| `LDAP_BIND_DN` |  | backend | `authentication/ldap` |
| `LDAP_BIND_PASSWORD` |  | backend | `authentication/ldap` |
| `LDAP_CA_CERT_FILE` |  | backend | `authentication/ldap` |
| `LDAP_EMAIL_ATTR` | `mail` | backend | `authentication/ldap` |
| `LDAP_ENABLED` | `False` | backend | `authentication/ldap` |
| `LDAP_GROUP_ATTR` | `memberOf` | backend | `authentication/ldap` |
| `LDAP_NAME_ATTR` | `cn` | backend | `authentication/ldap` |
| `LDAP_PORT` | `636` | backend | `authentication/ldap` |
| `LDAP_RECURSIVE_GROUPS` | `False` | backend | `authentication/ldap` |
| `LDAP_SEARCH_BASE` |  | backend | `authentication/ldap` |
| `LDAP_SERVER` |  | backend | `authentication/ldap` |
| `LDAP_TIMEOUT` | `10` | backend | `authentication/ldap` |
| `LDAP_TLS_SERVER_NAME` |  | backend | `authentication/ldap` |
| `LDAP_TLS_SKIP_VERIFY` | `False` | backend | `authentication/ldap` |
| `LDAP_USERNAME_ATTR` | `sAMAccountName` | backend | `authentication/ldap` |
| `LDAP_USER_GROUPS` |  | backend | `authentication/ldap` |
| `LDAP_USER_SEARCH_FILTER` | `({username_attr}={username})` | backend | `authentication/ldap` |
| `LDAP_USE_SSL` | `True` | backend | `authentication/ldap` |
| `LDAP_USE_TLS` | `False` | backend | `authentication/ldap` |
| `LLM_PROVIDER` |  | backend, scripts | `llm` |
| `LOCAL_AUTH_ENABLED` | `True` | backend | `authentication/local` |
| `LOGIN_BANNER_CLASSIFICATION` | `UNCLASSIFIED` | backend | `authentication/login-banner` |
| `LOGIN_BANNER_ENABLED` | `False` | backend | `authentication/login-banner` |
| `LOGIN_BANNER_TEXT` |  | backend | `authentication/login-banner` |
| `MAX_CONCURRENT_SESSIONS` | `5` | backend | `authentication/session` |
| `MFA_BACKUP_CODE_COUNT` | `10` | backend | `authentication/mfa` |
| `MFA_ENABLED` | `False` | backend | `authentication/mfa` |
| `MFA_ISSUER_NAME` | `OpenTranscribe` | backend | `authentication/mfa` |
| `MFA_REQUIRED` | `False` | backend | `authentication/mfa` |
| `MFA_REQUIRED_FOR_ADMINS` | `False` | backend | `authentication/mfa` |
| `MFA_TOKEN_EXPIRE_MINUTES` | `5` | backend | `authentication/mfa` |
| `OIDC_ADMIN_ROLE` | `admin` | backend | `authentication/oidc` |
| `OIDC_ALLOWED_GROUPS` |  | backend | `authentication/oidc` |
| `OIDC_AUDIENCE` |  | backend | `authentication/oidc` |
| `OIDC_BLOCKED_GROUPS` |  | backend | `authentication/oidc` |
| `OIDC_CALLBACK_URL` |  | backend | `authentication/oidc` |
| `OIDC_CLIENT_ID` |  | backend | `authentication/oidc` |
| `OIDC_CLIENT_SECRET` |  | backend | `authentication/oidc` |
| `OIDC_DISCOVERY_URL` |  | backend | `authentication/oidc` |
| `OIDC_ENABLED` | `False` | backend | `authentication/oidc` |
| `OIDC_INTERNAL_URL` |  | backend | `authentication/oidc` |
| `OIDC_ISSUER` |  | backend | `authentication/oidc` |
| `OIDC_REALM` | `opentranscribe` | backend | `authentication/oidc` |
| `OIDC_ROLES_CLAIM` | `realm_access.roles` | backend | `authentication/oidc` |
| `OIDC_SCOPES` | `openid email profile` | backend | `authentication/oidc` |
| `OIDC_SERVER_URL` |  | backend | `authentication/oidc` |
| `OIDC_TIMEOUT` | `30` | backend | `authentication/oidc` |
| `OIDC_USE_PKCE` | `True` | backend | `authentication/oidc` |
| `OIDC_VERIFY_AUDIENCE` | `True` | backend | `authentication/oidc` |
| `OIDC_VERIFY_ISSUER` | `True` | backend | `authentication/oidc` |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | backend, scripts | `llm` |
| `OLLAMA_MODEL_NAME` | `llama2:7b-chat` | backend, scripts | `llm` |
| `OPENAI_API_KEY` |  | backend, scripts | `llm` |
| `OPENAI_ASR_MODEL` | `gpt-4o-transcribe` | backend | `asr-providers` |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | backend | `llm` |
| `OPENAI_MODEL_NAME` | `gpt-4o-mini` | backend, scripts | `llm` |
| `OPENROUTER_API_KEY` |  | backend, scripts | `llm` |
| `OPENROUTER_BASE_URL` | `https://openrouter.ai/api/v1` | backend | `llm` |
| `OPENROUTER_HTTP_REFERER` | `https://github.com/attevon-llc/OpenTranscribe` | backend | `llm` |
| `OPENROUTER_MODEL_NAME` | `anthropic/claude-haiku-4.5` | backend, scripts | `llm` |
| `PASSWORD_BLOCKLIST_ENABLED` |  | backend | `authentication/password-policy` |
| `PASSWORD_CONTEXT_WORDS` |  | backend | `authentication/password-policy` |
| `PASSWORD_HIBP_ENABLED` | `False` | backend | `authentication/password-policy` |
| `PASSWORD_HISTORY_COUNT` | `24` | backend | `authentication/password-policy` |
| `PASSWORD_MAX_AGE_DAYS` | `60` | backend | `authentication/password-policy` |
| `PASSWORD_MAX_LENGTH` | `0` | backend | `authentication/password-policy` |
| `PASSWORD_MIN_LENGTH` | `12` | backend | `authentication/password-policy` |
| `PASSWORD_POLICY_ENABLED` | `True` | backend | `authentication/password-policy` |
| `PASSWORD_REQUIRE_DIGIT` | `True` | backend | `authentication/password-policy` |
| `PASSWORD_REQUIRE_LOWERCASE` | `True` | backend | `authentication/password-policy` |
| `PASSWORD_REQUIRE_SPECIAL` | `True` | backend | `authentication/password-policy` |
| `PASSWORD_REQUIRE_UPPERCASE` | `True` | backend | `authentication/password-policy` |
| `PKI_ADMIN_DNS` |  | backend | `authentication/pki` |
| `PKI_CA_CERT_PATH` |  | backend | `authentication/pki` |
| `PKI_CERT_DN_HEADER` | `X-Client-Cert-DN` | backend | `authentication/pki` |
| `PKI_CERT_HEADER` | `X-Client-Cert` | backend | `authentication/pki` |
| `PKI_CRL_CACHE_SECONDS` | `3600` | backend | `authentication/pki` |
| `PKI_ENABLED` | `False` | backend | `authentication/pki` |
| `PKI_OCSP_TIMEOUT_SECONDS` | `5` | backend | `authentication/pki` |
| `PKI_REVOCATION_SOFT_FAIL` |  | backend | `authentication/pki` |
| `PKI_TRUSTED_PROXIES` |  | backend | `authentication/pki` |
| `PKI_VERIFY_REVOCATION` | `False` | backend | `authentication/pki` |
| `PROXY_ALLOWED_DOMAINS` |  | backend | `authentication/proxy` |
| `PROXY_EMAIL_HEADER` | `X-Forwarded-Email` | backend | `authentication/proxy` |
| `PROXY_ENABLED` | `False` | backend | `authentication/proxy` |
| `PROXY_GROUPS_HEADER` |  | backend | `authentication/proxy` |
| `PROXY_GROUPS_SEPARATOR` | `,` | backend | `authentication/proxy` |
| `PROXY_JIT_PROVISIONING` | `True` | backend | `authentication/proxy` |
| `PROXY_NAME_HEADER` | `X-Forwarded-User` | backend | `authentication/proxy` |
| `PROXY_ROLE_HEADER` |  | backend | `authentication/proxy` |
| `PROXY_SHARED_SECRET` |  | backend | `authentication/proxy` |
| `PROXY_TRUSTED_PROXIES` |  | backend | `authentication/proxy` |
| `PYANNOTE_API_KEY` |  | backend | `asr-providers` |
| `PYANNOTE_MODEL` | `parakeet` | backend | `asr-providers` |
| `RATE_LIMIT_AUTH_PER_MINUTE` | `10` | backend | `authentication/lockout` |
| `RATE_LIMIT_ENABLED` | `True` | backend | `authentication/lockout` |
| `REQUIRE_ACCOUNT_APPROVAL` | `False` | backend | `authentication/local` |
| `SAML_ADMIN_GROUP` |  | backend | `authentication/saml` |
| `SAML_ALLOWED_GROUPS` |  | backend | `authentication/saml` |
| `SAML_BLOCKED_GROUPS` |  | backend | `authentication/saml` |
| `SAML_EMAIL_ATTRIBUTE` | `http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress` | backend | `authentication/saml` |
| `SAML_ENABLED` | `False` | backend | `authentication/saml` |
| `SAML_GROUPS_ATTRIBUTE` | `groups` | backend | `authentication/saml` |
| `SAML_IDP_ENTITY_ID` |  | backend | `authentication/saml` |
| `SAML_IDP_SLO_URL` |  | backend | `authentication/saml` |
| `SAML_IDP_SSO_URL` |  | backend | `authentication/saml` |
| `SAML_IDP_X509_CERT` |  | backend | `authentication/saml` |
| `SAML_NAME_ATTRIBUTE` | `http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name` | backend | `authentication/saml` |
| `SAML_SIGN_AUTHN_REQUESTS` | `False` | backend | `authentication/saml` |
| `SAML_SP_ACS_URL` |  | backend | `authentication/saml` |
| `SAML_SP_ENTITY_ID` |  | backend | `authentication/saml` |
| `SAML_SP_PRIVATE_KEY` |  | backend | `authentication/saml` |
| `SAML_SP_SLS_URL` |  | backend | `authentication/saml` |
| `SAML_SP_X509_CERT` |  | backend | `authentication/saml` |
| `SAML_WANT_ASSERTIONS_SIGNED` | `True` | backend | `authentication/saml` |
| `SAML_WANT_MESSAGES_SIGNED` | `True` | backend | `authentication/saml` |
| `SEARCH_COMBINATION_TECHNIQUE` | `arithmetic_mean` | backend | `search` |
| `SEARCH_COMBINATION_WEIGHTS` |  | backend | `search` |
| `SEARCH_FUSION_STRATEGY` | `rrf` | backend | `search` |
| `SEARCH_HYBRID_MIN_SCORE` | `0.005` | backend | `search` |
| `SEARCH_NORMALIZATION_TECHNIQUE` | `min_max` | backend | `search` |
| `SEARCH_RRF_RANK_CONSTANT` | `30` | backend | `search` |
| `SEARCH_RRF_WINDOW_SIZE` | `500` | backend | `search` |
| `SEARCH_SEMANTIC_HIGH_CONFIDENCE` | `0.01` | backend | `search` |
| `SEARCH_SEMANTIC_SUPPRESS_RATIO` | `0.2` | backend | `search` |
| `SESSION_ABSOLUTE_TIMEOUT_MINUTES` | `480` | backend | `authentication/session` |
| `SESSION_IDLE_TIMEOUT_MINUTES` | `15` | backend | `authentication/session` |
| `SMTP_FROM` | `noreply@example.com` | backend | `authentication/mail` |
| `SMTP_HOST` |  | backend | `authentication/mail` |
| `SMTP_PASSWORD` |  | backend | `authentication/mail` |
| `SMTP_PORT` | `587` | backend | `authentication/mail` |
| `SMTP_USER` |  | backend | `authentication/mail` |
| `SMTP_USE_TLS` | `True` | backend | `authentication/mail` |
| `SPEECHMATICS_API_KEY` |  | backend | `asr-providers` |
| `SPEECHMATICS_MODEL` | `standard` | backend | `asr-providers` |
| `TINFOIL_API_KEY` |  | backend | `llm` |
| `TINFOIL_BASE_URL` | `https://inference.tinfoil.sh/v1` | backend | `llm` |
| `TINFOIL_MODEL_NAME` | `gpt-oss-120b` | backend | `llm` |
| `VERTEX_MODEL_NAME` | `google/gemini-3.8-flash` | backend | `llm` |
| `VERTEX_PROJECT_ID` |  | backend | `llm` |
| `VERTEX_REGION` | `global` | backend | `llm` |
| `VLLM_API_KEY` |  | backend, scripts | `llm` |
| `VLLM_BASE_URL` | `http://localhost:8012/v1` | backend, scripts | `llm` |
| `VLLM_MODEL_NAME` | `gpt-oss` | backend, scripts | `llm` |
| `YOUTUBE_DOWNLOAD_RATE_LIMIT` | `30/h` | backend | `task-health/youtube-policy` |
| `YOUTUBE_PLAYLIST_STAGGER_ENABLED` | `True` | backend | `task-health/youtube-policy` |
| `YOUTUBE_PLAYLIST_STAGGER_INCREMENT` | `5` | backend | `task-health/youtube-policy` |
| `YOUTUBE_PLAYLIST_STAGGER_MAX_SECONDS` | `30` | backend | `task-health/youtube-policy` |
| `YOUTUBE_PLAYLIST_STAGGER_MIN_SECONDS` | `5` | backend | `task-health/youtube-policy` |
| `YOUTUBE_PRE_DOWNLOAD_JITTER_ENABLED` | `True` | backend | `task-health/youtube-policy` |
| `YOUTUBE_PRE_DOWNLOAD_JITTER_MAX_SECONDS` | `15` | backend | `task-health/youtube-policy` |
| `YOUTUBE_PRE_DOWNLOAD_JITTER_MIN_SECONDS` | `2` | backend | `task-health/youtube-policy` |

### Advanced: `.env` only

Read when a container starts or before the database is up. Add a line to `.env` only to change the default.

| Name | Default | Read by |
| --- | --- | --- |
| `ALERTMANAGER_PORT` | `5188` | compose |
| `ALERTMANAGER_WEBHOOK_TOKEN` |  | backend |
| `ALLOW_INSECURE_COOKIES` | `False` | backend |
| `ALLOW_UNENCRYPTED_OBJECT_STORE` | `False` | backend |
| `API_MEDIATED_UPLOAD_ENABLED` | `True` | backend |
| `API_PREFIX` | `/api` | backend |
| `API_THREADPOOL_SIZE` | `0` | backend |
| `APP_VERSION` |  | backend, compose, scripts |
| `ASR_ALLOW_PRIVATE_ENDPOINTS` | `False` | backend |
| `AUDIT_LOG_ASYNC_INDEXING` | `True` | backend |
| `AUDIT_LOG_ENABLED` | `True` | backend |
| `AUDIT_LOG_FALLBACK_ENABLED` | `True` | backend |
| `AUDIT_LOG_FALLBACK_PATH` | `/var/log/opentranscribe/audit-fallback.jsonl` | backend |
| `AUDIT_LOG_FORMAT` | `json` | backend |
| `AUDIT_LOG_TO_OPENSEARCH` | `True` | backend |
| `AUTHENTIK_BOOTSTRAP_EMAIL` | `admin@example.com` | compose |
| `AUTHENTIK_BOOTSTRAP_PASSWORD` | `admin_password` | compose |
| `AUTHENTIK_DB_PASSWORD` | `authentik-test-only` | compose |
| `AUTHENTIK_PORT` | `9022` | compose |
| `AUTHENTIK_SECRET_KEY` | `dev-test-secret-key-not-for-production` | compose |
| `AWS_ACCESS_KEY_ID` |  | backend |
| `AWS_DEFAULT_REGION` |  | backend |
| `AWS_REGION` | `us-east-1` | backend |
| `AWS_SECRET_ACCESS_KEY` |  | backend |
| `AWS_TRANSCRIBE_VOCABULARY_NAME` |  | backend |
| `BACKEND_BIND_HOST` | `127.0.0.1` | compose |
| `BACKEND_IMAGE` | `davidamacey/opentranscribe-backend:${OT_IMAGE_TAG:-latest}` | compose |
| `BACKEND_LITE_IMAGE` | `davidamacey/opentranscribe-backend-lite:${OT_IMAGE_TAG:-latest}` | compose, scripts |
| `BACKEND_PORT` | `5174` | compose, scripts |
| `BACKUP_MIRROR_HOST_PATH` | `./media-mirror` | compose |
| `BACKUP_OVERLAY_ENABLED` |  | scripts |
| `BEDROCK_MAX_ATTEMPTS` | `8` | backend |
| `BEDROCK_RETRY_MODE` | `adaptive` | backend |
| `BROKER_ORPHAN_MAX_REQUEUES` | `5` | backend |
| `BROKER_ORPHAN_STALE_SECONDS` | `120` | backend |
| `BROKER_ORPHAN_SWEEP_INTERVAL_SECONDS` | `60` | backend |
| `BROKER_ORPHAN_UNTRACKED_STALE_SECONDS` | `600` | backend |
| `BUILD_TIME` |  | backend, scripts |
| `CACHE_BUCKET_NAME` | `processed-videos` | backend |
| `CELERY_BROKER_URL` |  | backend |
| `CELERY_HARD_TIME_LIMIT` | `11700` | backend |
| `CELERY_PROC_ALIVE_TIMEOUT` | `30.0` | backend |
| `CELERY_REDIS_CONNECT_TIMEOUT` | `10.0` | backend |
| `CELERY_REDIS_SOCKET_TIMEOUT` | `30.0` | backend |
| `CELERY_REDIS_SSL_CERT_REQS` | `required` | backend |
| `CELERY_RESULT_BACKEND` |  | backend |
| `CELERY_SOFT_TIME_LIMIT` | `10800` | backend |
| `CELERY_VISIBILITY_TIMEOUT` | `21600` | backend |
| `CELERY_WORKER_MAX_MEMORY_PER_CHILD_KB` | `0` | backend |
| `CELERY_WORKER_MAX_TASKS_PER_CHILD` | `0` | backend |
| `CELERY_WORKER_SOFT_SHUTDOWN_ON_IDLE` | `True` | backend |
| `CELERY_WORKER_SOFT_SHUTDOWN_TIMEOUT` | `30.0` | backend |
| `CHAT_MAX_CONCURRENT_STREAMS_GLOBAL` | `64` | backend |
| `CHAT_THREADPOOL_SIZE` | `0` | backend |
| `CLOUD_ASR_CONCURRENCY` | `16` | compose |
| `COMPOSE_PROJECT_NAME` | `opentranscribe` | compose, scripts |
| `CONTAINER_UID_GID` | `1000:999` | compose, scripts |
| `CORE_SHA` |  | backend |
| `CORS_ORIGINS` | `['http://localhost:5173', 'http://127.0.0.1:5173']` | backend, compose |
| `CPU_WORKER_CONCURRENCY` | `8` | compose |
| `DATABASE_URL` |  | backend |
| `DATA_DIR` |  | backend, scripts |
| `DB_APPLICATION_NAME` |  | backend |
| `DB_IDLE_IN_TRANSACTION_TIMEOUT_MS` | `300000` | backend |
| `DB_MAX_OVERFLOW` | `15` | backend |
| `DB_OVERLOAD_RETRY_AFTER_SECONDS` | `2` | backend |
| `DB_POOL_SIZE` | `15` | backend |
| `DB_POOL_TIMEOUT_SECONDS` | `5.0` | backend |
| `DB_STARTUP_WAIT_S` | `120` | backend |
| `DB_STATEMENT_TIMEOUT_MS` | `30000` | backend |
| `DEBUG` |  | backend |
| `DEMO_MODE` | `False` | backend, scripts |
| `DEMO_RATE_LIMIT_PER_MINUTE` | `120` | backend, compose |
| `DEMO_STATUS_FILE` |  | backend |
| `DEMO_USER_EMAIL` | `demo@example.com` | backend, compose |
| `DEMO_USER_PASSWORD` |  | backend, compose |
| `DEMO_WORKER_REPLICAS` | `0` | compose |
| `DENO_NO_UPDATE_CHECK` | `1` | compose |
| `DEPLOYMENT_EDITION` | `community` | backend |
| `DETECTED_DEVICE` |  | scripts |
| `DEV_ACCOUNT_LOCKOUT_DURATION_MINUTES` | `1` | compose |
| `DEV_ACCOUNT_LOCKOUT_THRESHOLD` | `100` | compose |
| `DEV_MAX_CONCURRENT_SESSIONS` | `1000` | compose |
| `DEV_PASSWORD_MAX_AGE_DAYS` | `0` | compose |
| `DEV_RATE_LIMIT_AUTH_METHODS_PER_MINUTE` | `600` | compose |
| `DEV_RATE_LIMIT_AUTH_PER_MINUTE` | `120` | compose |
| `DEV_RATE_LIMIT_DIRECTORY_PER_MINUTE` | `600` | compose |
| `DEV_RATE_LIMIT_SEARCH_PER_MINUTE` | `300` | compose |
| `DEV_WS_HANDSHAKES_PER_IP_PER_MINUTE` | `1200` | compose |
| `DOCKER_RUNTIME` |  | scripts |
| `DOCS_BIND_HOST` | `127.0.0.1` | compose |
| `DOCS_PORT` | `5183` | compose |
| `DOWNLOAD_CONCURRENCY` | `5` | compose |
| `DOWNLOAD_MAX_TASKS` | `10` | compose |
| `DO_NOT_TRACK` | `1` | backend, compose |
| `EMBEDDINGS_A_DTYPE` | `float32` | compose |
| `EMBEDDINGS_A_MEM_LIMIT` | `1536m` | compose |
| `EMBEDDINGS_A_MODEL_ID` | `sentence-transformers/all-MiniLM-L6-v2` | compose |
| `EMBEDDINGS_A_PORT` | `5191` | compose |
| `EMBEDDINGS_A_REVISION` | `1110a243fdf4706b3f48f1d95db1a4f5529b4d41` | compose |
| `EMBEDDINGS_B_DTYPE` | `float32` | compose |
| `EMBEDDINGS_B_MEM_LIMIT` | `1536m` | compose |
| `EMBEDDINGS_B_MODEL_ID` | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | compose |
| `EMBEDDINGS_B_PORT` | `5192` | compose |
| `EMBEDDINGS_B_REVISION` | `e8f8c211226b894fcb81acc59f3b34ba3efd5f42` | compose |
| `EMBEDDINGS_CACHE_MODE` | `rw` | compose |
| `EMBEDDINGS_CPUS` | `2` | compose |
| `EMBEDDINGS_CPU_IMAGE` | `ghcr.io/huggingface/text-embeddings-inference:cpu-1.10.1@sha256:65757d88b73e0a897d63716e4069116e90789b3dd7524dab420133f175e3718f` | compose |
| `EMBEDDINGS_C_DTYPE` | `float32` | compose |
| `EMBEDDINGS_C_MEM_LIMIT` | `1536m` | compose |
| `EMBEDDINGS_C_MODEL_ID` |  | compose |
| `EMBEDDINGS_C_PORT` | `5193` | compose |
| `EMBEDDINGS_C_REVISION` |  | compose |
| `EMBEDDINGS_GPU_BUDGET_MB` |  | scripts |
| `EMBEDDINGS_GPU_DEVICE_ID` | `1` | compose, scripts |
| `EMBEDDINGS_GPU_IMAGE` | `ghcr.io/huggingface/text-embeddings-inference:86-1.10.1@sha256:097109eeac801e1ddc330d555261715a504517b2b8a9f3c7e30c0a5262d0c0c6` | compose |
| `EMBEDDINGS_HF_OFFLINE` | `0` | compose |
| `EMBEDDINGS_RAM_BUDGET_MB` |  | scripts |
| `EMBEDDINGS_TOKENIZATION_WORKERS` | `2` | compose |
| `ENABLE_API_DOCS` | `False` | backend |
| `ENABLE_BENCHMARK_TIMING` | `False` | backend |
| `ENABLE_OVERLAP_DETECTION` | `True` | backend |
| `ENABLE_SEGMENT_DEDUP` | `True` | backend |
| `ENCRYPTION_ALGORITHM_V3` | `AES-256-GCM` | backend |
| `ENGINE_BUILD_JOBS` |  | compose |
| `ENGINE_GPU_B_DECLARED` |  | compose |
| `ENGINE_GPU_B_DEVICE_ID` |  | compose |
| `ENGINE_GPU_B_OPERATOR_FILE` | `./engine/config/slots/ot-engine-b.toml` | compose |
| `ENGINE_GPU_C_DECLARED` |  | compose |
| `ENGINE_GPU_C_DEVICE_ID` |  | compose |
| `ENGINE_GPU_C_OPERATOR_FILE` | `./engine/config/slots/ot-engine-c.toml` | compose |
| `ENGINE_GPU_DEVICE_ID` | `${GPU_DEVICE_ID:-0}` | compose, scripts |
| `ENGINE_GPU_DEVICE_IDS` |  | scripts |
| `ENGINE_GPU_D_DECLARED` |  | compose |
| `ENGINE_GPU_D_DEVICE_ID` |  | compose |
| `ENGINE_GPU_D_OPERATOR_FILE` | `./engine/config/slots/ot-engine-d.toml` | compose |
| `ENGINE_MODELS_DIR` | `${MODEL_CACHE_DIR:-./models}/engine` | compose, scripts |
| `ENGINE_RESERVED_EXTERNAL_MB` |  | scripts |
| `ENGINE_SHARED_MODELS_DIR` | `${MODEL_CACHE_DIR:-./models}/engine` | compose, scripts |
| `ENGINE_SHARED_VOLUME_ENABLED` |  | backend |
| `ENGINE_SHARED_VOLUME_PATH` |  | backend |
| `ENGINE_TARGET_CACHE_ID` | `engine-target-${PWD}` | compose |
| `ENVIRONMENT` | `production` | backend, scripts |
| `ERASURE_JOURNAL_BACKEND` | `file` | backend |
| `ERASURE_JOURNAL_OBJECT_PREFIX` | `gdpr/erasure-journal/` | backend |
| `FIPS_MIGRATION_MODE` | `compatible` | backend |
| `FIPS_MODE` | `False` | backend |
| `FIPS_VALIDATE_ENTROPY` | `True` | backend |
| `FIPS_VERSION` | `140-3` | backend |
| `FLOWER_PORT` | `5175` | compose, scripts |
| `FLOWER_URL_PREFIX` | `flower` | compose |
| `FLOWER_USER` | `admin` | compose |
| `FRONTEND_URL` | `http://localhost:5173` | backend |
| `GIT_SHA` |  | backend, compose, scripts |
| `GOOGLE_APPLICATION_CREDENTIALS` |  | backend |
| `GOOGLE_CLOUD_PROJECT` |  | backend |
| `GPU_CONCURRENT_REQUESTS` | `1` | compose |
| `GPU_MAX_TASKS` | `100000` | compose |
| `GPU_SCALE_DEFAULT_WORKER` | `0` | compose, scripts |
| `GPU_SCALE_DEVICE_ID` |  | scripts |
| `GPU_SCALE_MAX_TASKS` | `500` | compose |
| `GPU_SCALE_POOL` | `threads` | compose |
| `GPU_SCALE_WORKERS` | `${OT_ENGINE_MAX_INFLIGHT:-2}` | compose, scripts |
| `GPU_WORKER_POOL` | `threads` | backend, compose |
| `GRAFANA_PASSWORD` | `admin` | compose |
| `GRAFANA_PORT` | `5185` | compose |
| `HF_HUB_DISABLE_TELEMETRY` | `1` | compose |
| `HF_HUB_OFFLINE` |  | backend |
| `HUGGINGFACE_TOKEN` |  | compose |
| `JAEGER_PORT` | `5194` | compose |
| `JWT_ALGORITHM` | `HS256` | backend |
| `JWT_ALGORITHM_V3` | `HS512` | backend |
| `KEY` |  | scripts |
| `KEYCLOAK_ADMIN` | `admin` | compose |
| `KEYCLOAK_ADMIN_PASSWORD` | `admin` | compose |
| `KEYCLOAK_PORT` | `8180` | compose |
| `LDAP_TEST_LDAPS_PORT` | `6360` | compose |
| `LDAP_TEST_PORT` | `3890` | compose |
| `LDAP_TEST_UI_PORT` | `17170` | compose |
| `LLM_ALLOW_PRIVATE_ENDPOINTS` | `False` | backend |
| `LLM_TEST_GPU_DEVICE_ID` | `2` | compose |
| `LLM_TEST_HF_CACHE_PATH` | `/mnt/nas/models/hf_vllm_models` | compose |
| `LLM_TEST_MODEL` | `Chunity/gemma-4-E4B-it-AWQ-4bit` | compose |
| `LLM_TEST_OLLAMA_CONTAINER_NAME` | `opentranscribe-llm-test-ollama` | compose |
| `LLM_TEST_OLLAMA_CTX` | `32768` | compose |
| `LLM_TEST_OLLAMA_KEEP_ALIVE` | `60m` | compose |
| `LLM_TEST_OLLAMA_MAX_QUEUE` | `512` | compose |
| `LLM_TEST_OLLAMA_PARALLEL` | `8` | compose |
| `LLM_TEST_OLLAMA_PORT` | `5196` | compose |
| `LLM_TEST_OLLAMA_TAG` | `0.40.13@sha256:b2f0122c476bc9fe7ce679d8bb4bd555351e25e2554eefb156f61cb0a89cf429` | compose |
| `LLM_TEST_PORT` | `5195` | compose |
| `LLM_TEST_SERVED_NAME` | `gemma-4-e4b` | compose |
| `LLM_TEST_VLLM_BATCHED_TOKENS` | `20000` | compose |
| `LLM_TEST_VLLM_CONTAINER_NAME` | `opentranscribe-llm-test-vllm` | compose |
| `LLM_TEST_VLLM_EXTRA_ARGS` |  | compose |
| `LLM_TEST_VLLM_GPU_UTIL` | `0.85` | compose |
| `LLM_TEST_VLLM_MAX_LEN` | `60000` | compose |
| `LLM_TEST_VLLM_MAX_SEQS` | `16` | compose |
| `LLM_TEST_VLLM_TAG` | `gemma4-cu130@sha256:0d152595cd940ea1e0890fa190a37b7a86e3f7f0f5048ac3e2e4c14529fea833` | compose |
| `LOADTEST_RESULTS_DIR` |  | backend |
| `LOG_FORMAT` | `text` | backend |
| `MAX_REQUEST_BODY_BYTES` | `1048576` | backend |
| `MAX_UPLOAD_BYTES` | `16106127360` | backend |
| `MEDIACMS_ALLOWED_HOSTS` |  | backend |
| `MEDIACMS_VERIFY_SSL` | `true` | backend |
| `MEDIA_BUCKET_NAME` | `opentranscribe` | backend, compose |
| `MEDIA_URL_EXPIRE_SECONDS` | `21600` | backend |
| `MFA_REQUIRE_REDIS` |  | backend |
| `MIGRATION_DATABASE_URL` |  | backend |
| `MIGRATION_LOCK_TIMEOUT_S` |  | backend |
| `MINIO_API_STALE_UPLOADS_EXPIRY` | `24h` | compose |
| `MINIO_CALLHOME_ENABLE` | `off` | compose |
| `MINIO_CONSOLE_PORT` | `5179` | compose, scripts |
| `MINIO_HOST` | `localhost` | backend |
| `MINIO_KMS_AUTO_ENCRYPTION` | `on` | backend, compose, scripts |
| `MINIO_NAS_PATH` | `/mnt/nas/opentranscribe-minio` | compose |
| `MINIO_PORT` | `5178` | backend, compose |
| `MINIO_PUBLIC_URL` |  | backend |
| `MINIO_SECURE` | `False` | backend |
| `MINIO_UPDATE` | `off` | compose |
| `MOCK_ASR_CONTAINER_NAME` | `opentranscribe-mock-asr` | compose |
| `MOCK_ASR_PORT` | `5198` | compose |
| `MOCK_ASR_SCENARIO` | `ok` | compose |
| `MOCK_LLM_CONTAINER_NAME` | `opentranscribe-mock-llm` | compose, scripts |
| `MOCK_LLM_PORT` | `5199` | compose |
| `MODELS_DIR` | `/app/models` | backend |
| `MODEL_BASE_DIR` |  | backend |
| `MULTIPART_THRESHOLD_MB` | `512` | backend |
| `NGINX_CERT_FILE` | `./nginx/ssl/server.crt` | compose, scripts |
| `NGINX_CERT_KEY` | `./nginx/ssl/server.key` | compose, scripts |
| `NLP_CONCURRENCY` | `4` | compose |
| `NLP_MAX_TASKS` | `50` | compose |
| `OPENSEARCH_ADMIN_PORT` | `5181` | compose |
| `OPENSEARCH_AUTH` | `basic` | backend |
| `OPENSEARCH_AWS_REGION` |  | backend |
| `OPENSEARCH_AWS_SERVICE` | `es` | backend |
| `OPENSEARCH_CHUNKS_INDEX` | `transcript_chunks` | backend |
| `OPENSEARCH_CHUNKS_INDEX_REPLICAS` | `0` | backend |
| `OPENSEARCH_CHUNKS_INDEX_SHARDS` | `1` | backend |
| `OPENSEARCH_DATA_PATH` | `/mnt/nvm/opentranscribe/os` | compose |
| `OPENSEARCH_DISABLE_SECURITY` | `true` | compose |
| `OPENSEARCH_EMBEDDING_MODE` | `local` | backend |
| `OPENSEARCH_ENABLED` | `True` | backend |
| `OPENSEARCH_HOST` | `localhost` | backend, scripts |
| `OPENSEARCH_INDEX_TIMEOUT_RETRIES` | `2` | backend |
| `OPENSEARCH_INDEX_TIMEOUT_S` | `60.0` | backend |
| `OPENSEARCH_NEURAL_MODEL` | `huggingface/sentence-transformers/all-MiniLM-L6-v2` | backend |
| `OPENSEARCH_NEURAL_MODEL_ID` |  | backend |
| `OPENSEARCH_NEURAL_PIPELINE` | `transcript-neural-ingest` | backend |
| `OPENSEARCH_NEURAL_SEARCH_ENABLED` | `True` | backend |
| `OPENSEARCH_PORT` | `5180` | backend, compose, scripts |
| `OPENSEARCH_SEARCH_PIPELINE` | `transcript-hybrid-search` | backend |
| `OPENSEARCH_SPEAKER_INDEX` | `speakers` | backend, scripts |
| `OPENSEARCH_SUMMARY_INDEX` | `transcript_summaries` | backend |
| `OPENSEARCH_TRANSCRIPT_INDEX` | `transcripts` | backend |
| `OPENSEARCH_USER` |  | backend |
| `OPENSEARCH_USE_TLS` | `false` | backend, compose |
| `OPENSEARCH_VERIFY_CERTS` | `False` | backend |
| `OPENTRANSCRIBE_DEMO_MODE` |  | backend |
| `OPENTRANSCRIBE_TELEMETRY` |  | backend |
| `OPENTRANSCRIBE_TELEMETRY_DEBUG` | `False` | backend |
| `OPENTRANSCRIBE_TELEMETRY_ENDPOINT` |  | backend |
| `OPENTRANSCRIBE_TELEMETRY_PROJECT_KEY` |  | backend |
| `OTEL_BSP_MAX_QUEUE_SIZE` |  | [OpenTelemetry SDK](https://opentelemetry.io/docs/specs/otel/configuration/sdk-environment-variables/) |
| `OTEL_BSP_SCHEDULE_DELAY` |  | [OpenTelemetry SDK](https://opentelemetry.io/docs/specs/otel/configuration/sdk-environment-variables/) |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `http://otel-collector:4318` | compose, [OpenTelemetry SDK](https://opentelemetry.io/docs/specs/otel/protocol/exporter/) |
| `OTEL_EXPORTER_OTLP_HEADERS` |  | [OpenTelemetry SDK](https://opentelemetry.io/docs/specs/otel/protocol/exporter/) |
| `OTEL_EXPORTER_OTLP_PROTOCOL` | `http/protobuf` | compose, [OpenTelemetry SDK](https://opentelemetry.io/docs/specs/otel/protocol/exporter/) |
| `OTEL_PYTHON_FASTAPI_EXCLUDED_URLS` | `health,ready,metrics` | compose, [OpenTelemetry FastAPI instrumentation](https://opentelemetry-python-contrib.readthedocs.io/en/latest/instrumentation/fastapi/fastapi.html) |
| `OTEL_RESOURCE_ATTRIBUTES` |  | [OpenTelemetry SDK](https://opentelemetry.io/docs/specs/otel/configuration/sdk-environment-variables/) |
| `OTEL_TRACES_SAMPLER` | `parentbased_always_on` | compose, [OpenTelemetry SDK](https://opentelemetry.io/docs/specs/otel/configuration/sdk-environment-variables/) |
| `OTEL_TRACES_SAMPLER_ARG` |  | [OpenTelemetry SDK](https://opentelemetry.io/docs/specs/otel/configuration/sdk-environment-variables/) |
| `OTLOAD_BOT_PASSWORD` |  | backend |
| `OTLOAD_SEED_OWNER_PASSWORD` |  | backend |
| `OT_DEV_IMAGE_TAG` | `latest` | compose, scripts |
| `OT_ENGINE_CATALOG_PROFILE` | `self_hosted` | compose |
| `OT_ENGINE_CPU_PROFILE` | `server` | compose |
| `OT_ENGINE_FLEET` |  | backend |
| `OT_ENGINE_GPU_PROFILE` | `cpu` | compose |
| `OT_ENGINE_GRPC_PORT` |  | backend |
| `OT_ENGINE_IMAGE` | `opentranscribe-engine:dev` | compose, scripts |
| `OT_ENGINE_INT8_MODELS` |  | scripts |
| `OT_ENGINE_INTERNAL_SECRET_FILE` |  | backend, scripts |
| `OT_ENGINE_LITE_IMAGE` | `davidamacey/opentranscribe-engine-lite:${OT_IMAGE_TAG:-latest}` | compose, scripts |
| `OT_ENGINE_MAX_INFLIGHT` | `2` | compose, scripts |
| `OT_ENGINE_OPTIONAL_SETS` |  | scripts |
| `OT_ENGINE_PLAYBACK_MAX_SESSIONS` | `3` | compose |
| `OT_ENGINE_READY_CACHE_TTL_S` | `8.0` | backend |
| `OT_ENGINE_SECRET_FILE` | `./secrets/ot_engine_internal_secret` | compose, scripts |
| `OT_ENGINE_STREAMING_MODELS` |  | scripts |
| `OT_ENGINE_URL` |  | backend, scripts |
| `OT_ENGINE__GPU__CLASSES` |  | scripts |
| `OT_ENGINE__GPU__DECLARED` |  | scripts |
| `OT_FORBIDDEN_GPUS` |  | scripts |
| `OT_HOME_CPU_CONCURRENCY` | `4` | compose |
| `OT_HOME_DOCS_REPLICAS` | `1` | compose |
| `OT_HOME_FLOWER_REPLICAS` | `1` | compose |
| `OT_HOME_IO_CONCURRENCY` | `8` | compose |
| `OT_KEEP_ONESHOT_CONTAINERS` |  | scripts |
| `OT_LIVE_KEY_FILE` | `/dev/null` | compose, scripts |
| `OT_LIVE_PUBLIC_KEYS_DIR` | `./secrets/live-keys` | compose |
| `OT_LIVE_TOKEN_KEY_FILE` |  | backend |
| `OT_STOP_GRACE_GPU` | `30` | compose, scripts |
| `OT_VITE_DEBUG` |  | compose |
| `OVERLAP_MIN_DURATION` | `0.25` | backend |
| `PASSWORD_BLOCKLIST_PATH` |  | backend |
| `PASSWORD_HIBP_TIMEOUT_SECONDS` | `3.0` | backend |
| `PASSWORD_HIBP_URL` | `https://api.pwnedpasswords.com/range` | backend |
| `PASSWORD_MIN_AGE_HOURS` | `24` | backend |
| `PBKDF2_ITERATIONS` | `210000` | backend |
| `PBKDF2_ITERATIONS_V3` | `600000` | backend |
| `PG_EFFECTIVE_CACHE_SIZE` | `1GB` | compose |
| `PG_EFFECTIVE_IO_CONCURRENCY` | `200` | compose |
| `PG_MAINTENANCE_WORK_MEM` | `128MB` | compose |
| `PG_MAX_CONNECTIONS` | `200` | compose |
| `PG_RANDOM_PAGE_COST` | `1.1` | compose |
| `PG_SHARED_BUFFERS` | `256MB` | compose |
| `PG_WORK_MEM` | `16MB` | compose |
| `PIPELINE_SCRATCH_DIR` |  | backend |
| `PIPELINE_SCRATCH_SHARED` | `True` | backend |
| `PKI_CRL_CACHE_MAX_SIZE` | `1000` | backend |
| `PKI_HTTPS_PORT` | `5182` | compose |
| `PKI_HTTP_PORT` | `5187` | compose |
| `PKI_OCSP_CACHE_MAX_SIZE` | `1000` | backend |
| `POSTGRES_APP_PASSWORD` |  | backend, compose |
| `POSTGRES_APP_ROLE_PROVISION` | `True` | backend |
| `POSTGRES_APP_USER` |  | backend, compose, scripts |
| `POSTGRES_DATA_PATH` | `/mnt/nvm/opentranscribe/pg` | compose |
| `POSTGRES_DB` | `opentranscribe` | backend, compose, scripts |
| `POSTGRES_HOST` | `localhost` | backend, scripts |
| `POSTGRES_PORT` | `5176` | backend, compose, scripts |
| `POSTGRES_SSLMODE` | `prefer` | backend |
| `POSTGRES_USER` | `postgres` | backend, compose, scripts |
| `PRELOAD_REDACTION_MODELS` | `False` | backend |
| `PRESIGNED_URL_MAX_SECONDS` | `21600` | backend |
| `PROJECT_NAME` | `Transcription App` | backend |
| `PROMETHEUS_MULTIPROC_DIR` |  | backend |
| `PROMETHEUS_PORT` | `5186` | compose |
| `PULL_POLICY` | `always` | compose |
| `RATE_LIMIT_API_PER_MINUTE` | `100` | backend |
| `RATE_LIMIT_AUTH_METHODS_PER_MINUTE` | `60` | backend |
| `RATE_LIMIT_DIRECTORY_PER_MINUTE` | `60` | backend |
| `RATE_LIMIT_LLM_OUTBOUND_PER_MINUTE` | `10` | backend |
| `RATE_LIMIT_SEARCH_PER_MINUTE` | `30` | backend |
| `RATE_LIMIT_TRUSTED_PROXIES` | `127.0.0.1/32,172.16.0.0/12` | backend, compose |
| `READINESS_CACHE_SECONDS` | `2.0` | backend |
| `READ_CACHE_ENABLED` | `True` | backend |
| `REDACTION_CONCURRENCY` | `2` | compose |
| `REDACTION_MAX_TASKS` | `200` | compose |
| `REDACTION_NICE` | `10` | compose |
| `REDACTION_PII_USE_GLINER` | `false` | backend, compose |
| `REDACTION_WORKER_POOL` | `threads` | compose |
| `REDIS_HOST` | `localhost` | backend |
| `REDIS_PORT` | `5177` | backend, compose, scripts |
| `REDIS_REQUEST_CONNECT_TIMEOUT_SECONDS` | `2.0` | backend |
| `REDIS_REQUEST_SOCKET_TIMEOUT_SECONDS` | `2.0` | backend |
| `REDIS_URL` |  | backend |
| `REDIS_USE_TLS` | `False` | backend |
| `REINDEX_PARALLEL_WORKERS` | `4` | backend |
| `REQUEST_DEADLINE_SECONDS` | `55.0` | backend |
| `RESTART_PROJECT` |  | scripts |
| `RUN_MIGRATIONS_ON_STARTUP` | `True` | backend |
| `S3_CONFIGURE_BUCKET_CORS` | `False` | backend |
| `S3_CORS_ALLOWED_ORIGINS` |  | backend |
| `S3_ENDPOINT_URL` |  | backend |
| `S3_REGION` |  | backend |
| `S3_USE_IAM_ROLE` | `True` | backend |
| `SCRATCH_TMPFS_SIZE` | `2g` | compose |
| `SEARCH_BOOST_SPEAKER` | `3.0` | backend |
| `SEARCH_BOOST_TITLE` | `2.0` | backend |
| `SEARCH_BULK_BATCH_SIZE` | `100` | backend |
| `SEARCH_COLLAPSE_MAX_CONCURRENT` | `20` | backend |
| `SEARCH_EAGER_GLOBAL_ORDINALS` |  | backend |
| `SEARCH_EMBEDDING_ALLOW_REMOTE_EGRESS` | `False` | backend |
| `SEARCH_EMBEDDING_INFLIGHT` | `2` | backend |
| `SEARCH_EMBEDDING_MAX_SPACES` | `3` | backend |
| `SEARCH_EMBEDDING_PROVIDER` | `remote` | backend |
| `SEARCH_EMBEDDING_REMOTE_API_KEY` |  | backend, compose |
| `SEARCH_EMBEDDING_REMOTE_URLS` | `http://text-embeddings-a:8080` | backend, compose, scripts |
| `SEARCH_FILE_SCORE_BETA` | `0.0` | backend |
| `SEARCH_HYBRID_BM25_EXACT_ONLY` | `False` | backend |
| `SEARCH_HYBRID_DISTINCT_GROUPS` |  | backend |
| `SEARCH_HYBRID_PAGINATION_DEPTH` | `0` | backend |
| `SEARCH_INDEX_RETRY_BASE_DELAY_S` | `30` | backend |
| `SEARCH_INDEX_RETRY_HORIZON_S` | `21600` | backend |
| `SEARCH_INDEX_RETRY_MAX_DELAY_S` | `600` | backend |
| `SEARCH_INDEX_ROLLBACK_RETENTION_HOURS` | `168` | backend |
| `SEARCH_INDEX_SWEEP_BATCH_SIZE` | `25` | backend |
| `SEARCH_INDEX_SWEEP_COOLDOWN_S` | `1800` | backend |
| `SEARCH_INDEX_SWEEP_LOOKBACK_HOURS` | `72` | backend |
| `SEARCH_LARGE_TRANSCRIPT_CHUNKS` | `500` | backend |
| `SEARCH_MAX_OVERFETCH` | `1000` | backend |
| `SEARCH_NEURAL_BATCH_SIZE` | `5` | backend |
| `SEARCH_PROFILE` | `False` | backend |
| `SEARCH_RECENCY_DECAY` | `0.5` | backend |
| `SEARCH_RECENCY_ENABLED` | `False` | backend |
| `SEARCH_RECENCY_SCALE_DAYS` | `180` | backend |
| `SEARCH_REQUEST_CACHE` | `True` | backend |
| `SEARCH_SUMMARY_RRF_WEIGHT` | `0.0` | backend |
| `SEARCH_SYNONYMS_HOST_DIR` | `${MODEL_CACHE_DIR:-./models}/opensearch-synonyms` | compose, scripts |
| `SETTINGS_CACHE_TTL` | `30` | backend |
| `SKIP_CELERY` |  | backend |
| `SKIP_S3` |  | backend |
| `SLOW_QUERY_MS` | `500` | backend |
| `SMB_TEST_PORT` | `4450` | compose |
| `SPEAKER_ATTRIBUTE_DETECTION_ENABLED` | `True` | backend |
| `SSL_CERT_FILE` |  | backend |
| `STEP_CA_PORT` | `9000` | compose |
| `STORAGE_BACKEND` | `minio` | backend, scripts |
| `STORAGE_PRESIGN_IDENTITY_ENABLED` | `True` | backend |
| `STORAGE_PUBLIC_URL` |  | backend |
| `STORAGE_TAG_PROBE_ENABLED` | `True` | backend |
| `TASK_HEARTBEAT_INTERVAL_SECONDS` | `30` | backend |
| `TASK_HEARTBEAT_TTL_SECONDS` | `120` | backend |
| `TASK_LOCK_LEASE_SECONDS` | `60` | backend |
| `TASK_MAX_DURATION_DEFAULT_SECONDS` | `1800` | backend |
| `TASK_MAX_DURATION_TRANSCRIPTION_SECONDS` | `3600` | backend |
| `TASK_RECOVERY_ORPHANED_HOURS` | `1` | backend |
| `TASK_RECOVERY_STALENESS_SECONDS` | `300` | backend |
| `TASK_REPLAY_MAX_AGE_SECONDS` | `86400` | backend |
| `TASK_REPLAY_MAX_ATTEMPTS` | `2` | backend |
| `TEMP_DIR` |  | backend |
| `TENANCY_MODE` | `auto` | backend, compose |
| `TESTING` |  | backend |
| `TEST_BCRYPT_ROUNDS` |  | backend |
| `THREADED_WORKER_DB_MAX_OVERFLOW` | `3` | compose |
| `THUMBNAIL_URL_EXPIRE_SECONDS` | `900` | backend |
| `TOKEN_REVOCATION_ENABLED` | `True` | backend |
| `TOTP_ALGORITHM` | `SHA1` | backend |
| `TOTP_VALID_WINDOW` | `1` | backend |
| `TRACING_ENABLED` | `false` | backend, compose |
| `TRANSCRIPTION_HEARTBEAT_INTERVAL_SECONDS` | `15` | backend |
| `TRANSCRIPTION_HEARTBEAT_TTL_SECONDS` | `90` | backend |
| `TRANSCRIPTION_INFRA_REQUEUE_ALERT_THRESHOLD` | `3` | backend |
| `TRANSCRIPTION_MAX_INFRA_REQUEUES` | `5` | backend |
| `TRANSCRIPTION_QUEUE_MAX_WAIT_SECONDS` | `604800` | backend |
| `TRANSCRIPTION_RECLAIM_GRACE_SECONDS` | `120` | backend |
| `TRANSCRIPT_IMPORT_MAX_BYTES` | `8388608` | backend |
| `USE_NATIVE_SPEAKER_EMBEDDINGS` | `True` | backend |
| `UVICORN_LIMIT_CONCURRENCY` | `512` | backend, compose |
| `UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN` | `30` | compose |
| `UVICORN_TIMEOUT_WORKER_HEALTHCHECK` | `30` | compose |
| `UVICORN_WORKERS` | `2` | compose |
| `VITE_FLOWER_URL_PREFIX` |  | frontend |
| `VITE_SENTRY_DSN` |  | frontend |
| `VITE_SENTRY_ENVIRONMENT` |  | frontend |
| `VITE_SENTRY_TRACES_SAMPLE_RATE` |  | frontend |
| `WATCH_ALLOW_PRIVATE_ENDPOINTS` | `True` | backend |
| `WATCH_FOLDER_PATH` |  | backend, scripts |
| `WATCH_HOST_PATH` | `./watch` | compose |
| `WATCH_TEMP_DIR` |  | backend |
| `WHISPER_BEAM_SIZE` | `5` | backend |
| `WORKER_DB_MAX_OVERFLOW` | `0` | compose |
| `WORKER_DB_POOL_SIZE` | `2` | compose |
| `WORKER_METRICS_PORT` |  | backend |
| `WS_HANDSHAKES_PER_IP_PER_MINUTE` | `60` | backend |
| `WS_MAX_SOCKETS_PER_PROCESS` | `2000` | backend |
| `WS_MAX_SOCKETS_PER_USER` | `20` | backend |
| `WS_SEND_QUEUE_SIZE` | `100` | backend |
| `YOUTUBE_COOKIE_BROWSER` |  | backend |
| `YOUTUBE_COOKIE_FILE` |  | backend |

{/*END GENERATED*/}

## Next Steps

- [Authentication Overview](../authentication/overview.md)
- [GPU Setup](../installation/gpu-setup.md)
- [Multi-GPU Scaling](./multi-gpu-scaling.md)
- [LLM Integration](../features/llm-integration.md)
