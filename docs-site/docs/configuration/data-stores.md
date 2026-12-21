---
title: "Data stores and volumes"
description: "Data stores and volumes"
---

Part of [Backup & Restore](../operations/backup-restore.md).

## What to Back Up

OpenTranscribe stores data across several services. Understanding each component helps you prioritize your backup strategy.

| Component | Docker Volume / Location | Contents | Priority |
|-----------|--------------------------|----------|----------|
| **PostgreSQL** | `postgres_data` | Users, transcripts, segments, speakers, settings | Critical |
| **Object store** (`minio` service, Silo) | `minio_data` | Uploaded media files (audio/video) | Critical |
| **OpenSearch — search indices** | `opensearch_data` | Full-text and vector transcript/chunk indices | Medium (rebuildable) |
| **OpenSearch — speaker indices** | `opensearch_data` (`speakers_v3` / `speakers_v4`) | **Speaker voiceprints** — the embeddings that make cross-file speaker identification work | **Critical** (NOT rebuildable) |
| **Redis** | `redis_data` | Task queue state, cache | Low (ephemeral) |
| **Model Cache** | `${MODEL_CACHE_DIR:-./models}/` | AI model weights (~2.5GB) | Low (re-downloadable) |
| **Configuration** | `.env`, `docker-compose.*.yml` | Environment and deployment config | Critical |

:::tip[Priority Guide]
**Critical** components contain irreplaceable data. **Medium** components can be rebuilt from critical data (e.g., reindexing). **Low** components are automatically regenerated or re-downloaded.
:::

:::danger[Speaker voiceprints are not "derived data"]
PostgreSQL stores **no embedding vectors**. `SpeakerProfile` carries only `embedding_count`
and `last_embedding_update` — the vectors themselves live *only* in the OpenSearch
`speakers_v*` indices. Re-deriving one needs the original media (which may be gone) plus a
GPU re-embed run; a reindex cannot produce it.

`backup` therefore writes a second artifact beside every dump:
`opentranscribe_backup_YYYYMMDD_HHMMSS.sql.voiceprints.ndjson`. **Keep the two files
together** — `restore` finds the voiceprint artifact by name and, if it is missing, tells
you plainly that whatever OpenSearch currently holds is what you now have.
:::

```mermaid
graph TB
    subgraph Critical["Critical - Back Up Always"]
        PG[(PostgreSQL<br/>Users, transcripts,<br/>speakers, settings)]
        MINIO[(Object store<br/>Media files)]
        ENV[".env Config"]
        VP[(OpenSearch speakers_v*<br/>Voiceprint embeddings)]
    end
    subgraph Rebuildable["Medium - Rebuildable from Critical Data"]
        OS[(OpenSearch<br/>Search indices)]
    end
    subgraph Ephemeral["Low - Regenerated Automatically"]
        REDIS[(Redis<br/>Task queue)]
        MODELS[Model Cache<br/>AI weights]
    end

    PG -->|reindex| OS
    MINIO -->|reprocess| OS
    MINIO -.->|GPU re-embed only,<br/>impossible if media deleted| VP
```
