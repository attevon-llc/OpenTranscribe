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
- Vector search for semantic search (neural search with ML Commons)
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
