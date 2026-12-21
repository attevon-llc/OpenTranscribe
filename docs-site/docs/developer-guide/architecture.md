---
title: Architecture
description: The services OpenTranscribe runs, how requests and background work flow between them, and where each concern lives in the code.
---

OpenTranscribe is built with a modular, scalable architecture designed for GPU efficiency.
This page is the map; the transcription pipeline, the queues and the response cache each have
their own page.

## System Overview

```mermaid
flowchart TB
    Browser([Browser]) <-->|HTTP/WS| Frontend

    subgraph Frontend["Frontend (Svelte/TypeScript)"]
        SPA[SPA + PWA]
    end

    Frontend <-->|REST API\nWebSocket| Backend

    subgraph Backend["Backend (FastAPI)"]
        API[REST API + WebSocket]
    end

    Backend <--> PostgreSQL[(PostgreSQL)]
    Backend <--> Silo[(Silo S3 object store)]
    Backend <--> OpenSearch[(OpenSearch)]
    Backend --> Redis[(Redis)]

    Redis --> Workers

    subgraph Workers["Celery Workers"]
        GPU[GPU Queue\nlocal transcription, local speaker detection]
        CloudASR[Cloud ASR Queue\ncloud transcription, cloud speaker detection]
        CPU[CPU Queue\npreprocess, postprocess, voiceprints]
        Download[Download Queue\nyt-dlp, URL fetch]
        NLP[NLP Queue\nsummarization, speaker ID]
        Embedding[Embedding Queue\nmigration, consistency]
        Utility[Utility Queue\nindexing, cleanup]
        Redaction[Redaction Queue\nPII/toxicity detection]
    end

    Workers --> PostgreSQL
    Workers --> Silo
    Workers --> OpenSearch
    Workers -->|WebSocket\nnotification| Browser
```


## System components

### Frontend (Svelte)

- Progressive Web App with TypeScript
- Responsive design with light and dark mode
- Real-time WebSocket updates
- Shared UI components in `frontend/src/components/ui/` (see its `CLAUDE.md` for the list)

### Backend (FastAPI)

- Async Python with a RESTful API and OpenAPI documentation
- WebSocket support for real-time progress
- Shared modules:
  - `app/core/enums.py`: the `FileStatus` enum, the single source of truth
  - `app/core/exceptions.py`: the exception hierarchy (`OpenTranscribeError` base)
  - `app/core/redis.py`: the shared Redis client via `get_redis()` (process-wide, created lazily)
  - `app/services/notifications/notification_service.py`: `send_task_notification()` and the other WebSocket senders
  - `app/services/transcripts/transcript_builders.py`: shared transcript formatting
  - `app/services/jobs/progress_tracker.py`: EWMA-based ETA for long-running tasks

### Workers (Celery)

Work is split into queues by resource type (`gpu`, `cloud-asr`, `cpu`, `download`, `nlp`,
`embedding`, `utility`, `redaction`, plus `engine`, `voiceprint-upgrade` and the default
queue) so a slow download or a GPU job never blocks unrelated work. The declared queues are
`CeleryQueues` in `backend/app/core/queues.py`. The [queue map](./queue-map.md) is generated
from the code and lists each queue's tasks, consumer service and concurrency per compose
layout; do not copy those numbers elsewhere.

Besides the workers, `docker-compose.yml` runs `celery-beat` (periodic tasks), `flower`
(worker monitoring), `migrate` (the one-shot migration that runs before the backend in
production), `docs` (this site) and `ot-engine`, the Rust engine that does transcription,
speaker detection, voiceprints, redaction detection and search embeddings. The engine is in
every stack, with its GPU reservation in `deploy/compose/docker-compose.engine-gpu.yml`, and
has no fallback: a missing or unready engine fails jobs visibly.

### Data layer

- **PostgreSQL**: relational data; schema changes only through Alembic
- **Object store** (service `minio`, currently the Silo fork): S3-compatible storage with private buckets and optional AES-256-GCM encryption at rest
- **OpenSearch 3.10.1**: full-text and vector search, with alias-based speaker indices
- **Redis**: Celery broker, pub/sub for WebSocket notifications and the [response cache](./response-cache.md)

## Transcription pipeline

One pure function plans each file, and a Celery chain runs the plan. The decision point, the
chain, speaker assignment, provenance and lite behaviour are on
[Transcription pipeline](./architecture-pipeline.md).

## Speaker index architecture

OpenSearch speaker indices sit behind the `speakers` alias, so a version upgrade swaps the
alias atomically with no data copy and no downtime. `speakers_v5` (engine voiceprints, 0.7.0
and later) is the active index; older concrete indices are `speakers_v3` and `speakers_v4`.
The alias is created on startup by `migrate_to_alias_based_indices()` and moved by
`swap_speaker_alias()` (`app/services/opensearch_service/aliases.py`). The index history and
migration steps are on [Speaker index aliases](./speaker-index-aliases.md).

```mermaid
flowchart LR
    App[Application Code] -->|read/write| Alias

    Alias["speakers (alias)"]

    Alias -.->|points to| V4
    Alias -.->|previously| V3

    V4["speakers_v5\n256-dim, engine voiceprints\n(active)"]
    V3["speakers_v4\n256-dim WeSpeaker\n(0.6.x, deleted after upgrade)"]

    Swap["Atomic Alias Swap\nswap_speaker_alias()"] -->|update| Alias

    style V4 fill:#4CAF50,color:#fff
    style V3 fill:#9E9E9E,color:#fff
    style Alias fill:#2196F3,color:#fff
```

## Embedding consistency self-healing

The system repairs mismatches between database speaker records and OpenSearch embeddings
(orphaned, missing or stale ones):

- It runs on startup, every 10 minutes (`celery_beat.py`) and from the admin UI.
- A run holds a lease that the check renews while it detects and dispatches and each repair
  batch renews per file. Only the batch that finishes the run releases it, so a running repair
  is never restarted. A run that stops renewing (crashed or stopped) loses the lease after
  2 hours.
- Each repair batch carries only its own files' speakers (at most 25 files and 400 speakers),
  so a large library cannot fill Redis with repair messages.
- Files that failed to repair are left out of scheduled checks for 24 hours; a manual Repair
  retries them.

## Database management

All schema changes use Alembic migrations:

- The database is bootstrapped entirely through Alembic; there is no SQL bootstrap file.
- Dev runs migrations on backend startup; production runs them in the one-shot `migrate`
  service before the backend starts.
- Detecting the schema version of an existing, untracked database lives in
  `app/db/migrations.py` (`_detect_schema_version()`), over the per-era probes in
  `app/db/schema_detect/`.

## Design decisions

### Protocol-based interfaces

Where a service needs a seam for testing, it depends on a small Python `Protocol` defined
beside its consumer (for example `SearchClient` in `app/services/chat/aggregation_queries.py`)
rather than on a concrete client. There is no central interfaces module.

### Content redaction service

Content redaction (PII, profanity, and toxicity moderation) runs on the dedicated `celery-redaction` CPU service following a **detect-once / cache-forever** model. Detection runs exactly once per transcript on this worker, which loads no model: it sends the segments to the engine's `Text.DetectPii` (the Rust ports of Presidio and spaCy `en_core_web_sm`, plus GLiNER when enabled) and `Text.Classify` (toxic-bert / multilingual XLM-R) at the bulk admission class. The resulting spans are cached on `transcript_segment.redactions` and `transcript_segment.toxicity`, so detection never re-runs unless segment text is edited or an admin upgrades a model.

Masking itself is a **read-time transform** (`services/redaction/spans.py:apply_redactions`) applied at every display and export surface (API formatting, subtitle and text exports, and redact-before-LLM). The full original transcript is always retained in the database; enabling or disabling redaction, changing categories, style, custom words or the allowlist only changes how the cached spans are rendered, never the stored text.

## Deployment models

- Development: docker-compose with hot reload (Vite dev server)
- Production: docker-compose with an NGINX reverse proxy and CSP headers
- Offline: air-gapped deployment with pre-cached models
- Cloud: AWS, GCP or Azure with GPU instances
- Lite: cloud-only transcription and speaker detection, no GPU required; voiceprints are still computed locally on CPU

See [Deployment Variants](../installation/deployment-variants.md) for what each image can run.

## Next steps

- [Transcription pipeline](./architecture-pipeline.md)
- [Response cache](./response-cache.md)
- [Queue map](./queue-map.md)
- [FFmpeg WebAssembly build](./ffmpeg-wasm-build.md)
- [Deployment Variants](../installation/deployment-variants.md)
- [Contributing](./contributing.md)
- [Docker Compose Installation](../installation/docker-compose.md)
