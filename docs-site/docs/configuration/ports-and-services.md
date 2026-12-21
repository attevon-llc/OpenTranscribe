---
title: "Ports, services and proxy routes"
description: "Ports, services and proxy routes"
---

Part of [Docker Compose Installation](../installation/docker-compose.md).

## Service Architecture

OpenTranscribe runs as a set of Docker services. The names below are the compose service names; the containers are `opentranscribe-<service>`.

### Core Services

**backend** (FastAPI)
- REST API server
- WebSocket support
- User authentication
- File management
- Host port: 5174 (`BACKEND_PORT`; 8080 inside the container)

**frontend** (Svelte + Vite in dev, NGINX in production)
- Svelte/TypeScript SPA
- Progressive Web App
- Host port: 5173 (`FRONTEND_PORT`)

**docs**
- The embedded documentation site, proxied at `/docs/` in the app
- Host port: 5183 (`DOCS_PORT`)

**postgres** (PostgreSQL 17)
- Main database
- User data, transcriptions, speakers
- Host port: 5176 (`POSTGRES_PORT`, loopback only)

**redis** (Redis 8)
- Celery message broker
- Task queue coordination
- Host port: 5177 (`REDIS_PORT`, loopback only)

### Storage Services

**minio** (the bundled S3 store; Silo since 0.6.0, see [Object Storage](../operations/object-storage.md))
- S3-compatible object storage
- Media files, audio, waveforms
- Host ports: 5178 (API, `MINIO_PORT`), 5179 (Console, `MINIO_CONSOLE_PORT`), both loopback only

**opensearch** (OpenSearch 3.10.1)
- Full-text search
- Vector search for semantic search (the vectors come from the engine; ML Commons computes them only with the legacy `opensearch` embedding provider)
- Alias-based speaker indices for zero-downtime upgrades
- Host ports: 5180 (`OPENSEARCH_PORT`), 5181 (`OPENSEARCH_ADMIN_PORT`), both loopback only

### Worker Services

All workers run the backend image and differ by the queues they consume.

- **celery-worker** - the `gpu` queue: dispatches transcription and speaker-detection jobs to the engine and waits for them
- **celery-cpu-worker** - CPU and utility queues
- **celery-nlp-worker** - NLP (summaries, topics) queue
- **celery-embedding-worker** - search indexing and embeddings
- **celery-download-worker** - media URL downloads
- **celery-cloud-asr-worker** - cloud ASR provider calls
- **celery-redaction** - content redaction
- **celery-beat** - scheduled tasks
- **internal-rpc** - the engine's calls back into the API (live heartbeats, voiceprint and checkpoint calls)
- **minio-init** - a one-shot that creates the engine's scoped upload user for live recordings
- **ot-engine** - the Rust engine, the only processing path (transcription, speaker detection, voiceprints, embeddings, personal-data detection, live sessions and playback); defined in `docker-compose.yml`, GPU reservation from `deploy/compose/docker-compose.engine-gpu.yml`. Its internal secret file (`./secrets/ot_engine_internal_secret`) is created by `opentranscribe.sh` before `up`

The multi-GPU profile adds `celery-worker-gpu-scaled` (`--gpu-scale`).

**flower** (Celery monitoring)
- Industry-standard task monitoring with persistent history
- Worker status, queue visibility, task inspection
- Basic auth protection (configured via `FLOWER_USER`/`FLOWER_PASSWORD`)
- Host port: 5175 (`FLOWER_PORT`, loopback only; 5555 inside the container)

### Custom Ports

Set the host ports in `.env`; the compose files already read them:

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

Every port except the frontend's is published on `127.0.0.1` only. `BACKEND_BIND_HOST` and `DOCS_BIND_HOST` (default `127.0.0.1`) move the API and docs ports. `FRONTEND_BIND_HOST` defaults to every interface when the frontend is the front door and to `127.0.0.1` behind the HTTPS overlay. See [Restricting Exposed Ports](../operations/production-deployment.md#restricting-exposed-ports).

### Ports

The following ports must be available:

| Service | Default Port | Purpose |
|---------|-------------|---------|
| Frontend | 5173 | Web interface |
| Backend API | 5174 | API endpoints |
| Flower | 5175 | Task monitoring |
| PostgreSQL | 5176 | Database (loopback only) |
| Redis | 5177 | Task queue (loopback only) |
| Object store (`minio`) | 5178 (API), 5179 (console) | Object storage (loopback only) |
| OpenSearch | 5180 (API), 5181 (admin) | Search engine (loopback only) |
| Docs | 5183 | Embedded documentation site |

Each is set by a `*_PORT` variable in `.env` (for example `FRONTEND_PORT`, `POSTGRES_PORT`).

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
| 5178 / 5179 | Object store API / console | `127.0.0.1` only |
| 5180 / 5181 | OpenSearch API / admin | `127.0.0.1` only |
| 5175 | Flower | `127.0.0.1` only |

Unsetting a `*_PORT` variable does not remove its mapping (each is written `${VAR:-default}`). See [Production Deployment: Restricting Exposed Ports](../operations/production-deployment.md#restricting-exposed-ports).

### Proxy Routes

| Path | Upstream | Purpose |
|------|----------|---------|
| `/` | `frontend:8080` | Svelte SPA |
| `/api/ws` | `backend:8080` | WebSocket notifications |
| `/api/` | `backend:8080` | REST API |
| `/docs/` | `docs:8080` | Embedded documentation site |
| `/flower/` | `flower:5555` | Celery monitoring dashboard (admin and super admin only: nginx checks the session with `auth_request`, then sends Flower's own Basic credential from `FLOWER_USER`/`FLOWER_PASSWORD`) |
| `/minio/` | `minio:9001` | Object store console |
| `/s3/` | `minio:9000` | S3 API (presigned URLs) |
| `/metrics`, `/metrics/queues` | _(none)_ | Answered with 404 at the proxy; Prometheus scrapes the backend over the internal network |

`flower` is optional: the public demo runs none. nginx therefore resolves it per request through
Docker's DNS (`resolver 127.0.0.11`) instead of at startup, so with no Flower `/flower/` answers
502 and every other route keeps working. The frontend image does the same for `/docs/`. A custom
nginx config that names an optional service literally in `proxy_pass` will refuse to start with
`host not found in upstream` when that service is not running.

---

4. Database Hardening, 6. Redis Security, 7. OpenSearch Security: see [Harden PostgreSQL, Redis and OpenSearch](../operations/hardening-data-stores.md).

## Routes

With NGINX active everything is served from one HTTPS port.

| Path | Destination | Description |
|------|-------------|-------------|
| `/` | Frontend | Svelte SPA |
| `/docs/` | Docs | Embedded documentation site |
| `/api/ws` | Backend WebSocket | Real-time notifications |
| `/api/` | Backend REST API | All API endpoints |
| `/flower/` | Flower | Celery task monitoring |
| `/minio/` | Object store console | S3 storage management |
| `/s3/` | Object store API | Presigned upload and playback URLs |
