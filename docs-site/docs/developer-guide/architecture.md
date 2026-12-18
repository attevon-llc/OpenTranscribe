---
---

# Architecture

OpenTranscribe is built with a modern, scalable architecture designed for modularity and GPU efficiency.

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
    Backend <--> MinIO[(S3 object store)]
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
    Workers --> MinIO
    Workers --> OpenSearch
    Workers -->|WebSocket\nnotification| Browser
```

## System Components

### Frontend (Svelte)
- Progressive Web App with TypeScript
- Responsive design with light/dark mode
- Real-time WebSocket updates
- Shared UI component library (`src/components/ui/`): BaseModal, Button, FormField, Toggle, Banner, Badge, EmptyState, Spinner, ProgressBar, SkeletonLoader

### Backend (FastAPI)
- Async Python with RESTful API
- OpenAPI documentation
- WebSocket support for real-time progress
- Modular shared modules:
  - `app/core/enums.py` — centralized FileStatus enum (single source of truth)
  - `app/core/exceptions.py` — custom exception hierarchy (`OpenTranscribeError` base)
  - `app/core/redis.py` — shared Redis singleton via `get_redis()` (process-wide, lazily created)
  - `app/services/notifications/notification_service.py` — unified `send_task_notification()` wrapper
  - `app/services/transcripts/transcript_builders.py` — shared transcript formatting functions
  - `app/services/jobs/progress_tracker.py` — EWMA-based ETA for all long-running tasks

### Workers (Celery)
- **GPU Queue**: Local Whisper transcription and this server's speaker detection (concurrency=1)
- **Cloud ASR Queue**: Cloud transcription providers and cloud speaker detection (pyannote.ai, or a vendor used only for its speakers)
- **CPU Queue**: Audio preprocessing, postprocessing, the voiceprint stage (concurrency=8). The same worker also drains `utility`
- **Download Queue**: YouTube/URL downloads
- **NLP Queue**: LLM features (summarization, speaker ID)
- **Embedding Queue**: Speaker embedding extraction
- **Utility Queue**: Maintenance, error handlers
- **Redaction Queue**: PII / toxicity / profanity detection (dedicated `celery-redaction` CPU service)

### Data Layer
- **PostgreSQL**: Relational data with Alembic-only migrations (no SQL bootstrap file)
- **Object store** (service `minio`, currently the Silo fork): S3-compatible object storage with private buckets and optional AES-256-GCM encryption at rest
- **OpenSearch 3.10.1**: Full-text and vector search with alias-based speaker indices
- **Redis**: Task queue broker and caching singleton

## Transcription Pipeline

Transcription and speaker detection are chosen independently, and each can run on this server
or at a cloud vendor. One pure function decides how a file is processed, and every stage
follows its answer. Which combinations each image supports is listed in
[Deployment Variants](../installation/deployment-variants.md).

### The plan: one decision point

`services/pipeline_plan.py` `resolve_pipeline_plan(PlanInputs) -> PipelinePlan` takes the
user's transcription choice, their speaker-detection choice, the deployment (full or lite),
the model's capabilities from the ASR catalog and the admin's local engine, and returns:

- **Transcription**: `local_gpu` (this server's engine, on its GPU or CPU threads, a lightweight per-file model included) or `cloud`, the
  queue it runs on, and the timing the model returns (`word`, `segment` or `none`).
- **Speaker detection**: which detector runs (`asr` = the transcription vendor's own speakers,
  `local` = this server, `pyannote_ai`, `asr_config` = another saved provider used only for
  its speakers, or `off`) and how (`inline_asr`, `inline_local`, `parallel_cloud`,
  `post_stage_local`, `post_stage_cloud`, `none`).
- **Voiceprints**: always computed on this server (`inline_native` after this server's
  engine, otherwise `embedding_stage` on the `cpu` queue). A vendor's voiceprints are never used.
- **Issues**: each with a stable code and a fixed sentence. Only `error` severity blocks.

`services/pipeline_plan_inputs.py` gathers the inputs. The same resolver answers
`GET /api/user-settings/pipeline` (the read-only pipeline view in Settings) and validates
settings changes, so what Settings shows cannot disagree with what runs.

There is no forced-alignment step and no wav2vec2 alignment model: local Whisper produces word
timestamps itself, and a cloud model that returns no timestamps is refused for every speaker
detector rather than aligned after the fact.

### The chain

`tasks/transcription/dispatch.py` resolves the plan **once** per run. A plan with a blocking
issue is refused before anything is published: the file goes to ERROR with the issue's fixed
sentence. Otherwise the plan travels in the chain context (`plan.to_context()`) and every
stage reads it from there:

```text
preprocess (cpu)
  → transcribe (engine | cloud-asr)
  → postprocess (cpu)
      → post stage: rediarize_task (cloud-asr for a vendor, gpu for this server)
      | voiceprint stage (cpu)
      | inline voiceprints (no extra task)
```

1. **Preprocess** (`cpu`): downloads the media, extracts and normalizes audio with FFmpeg,
   stages the WAV for the next stage, and reads media metadata.
2. **Transcribe** on the plan's queue:
   - `gpu`: a local file. The task submits an engine job (`engine_job`) and waits for it;
     the engine runs Whisper or Parakeet, VAD, speaker detection and, when enabled, word
     alignment, and returns the assembled transcript with per-speaker vectors. When the plan
     says `inline_local`, speaker detection is part of that same job.
   - `cloud-asr`: a cloud vendor. With `inline_asr` the vendor's own speakers are used; with
     `parallel_cloud` a cloud detector runs beside the transcription in the same task.
3. **Postprocess** (`cpu`) indexes the transcript, dispatches downstream work (summary, topics,
   speaker attributes) and hands speaker work to one of:
   - the **post stage** when the plan says `post_stage_local` or `post_stage_cloud`:
     `rediarize_task` with the plan's detector, on `cloud-asr` for a vendor (no GPU slot is
     held while the vendor works) or on the GPU queue for this server's engine. It re-splits
     the saved segments at speaker changes and then runs the voiceprint step. A vendor failure
     is not fatal: the transcript is kept and the failure is recorded.
   - the **voiceprint stage** (`embedding_stage`, `cpu`) for speakers that came from a cloud
     vendor without vectors.
   - **inline voiceprints** (`inline_native`), matched right in postprocess from the vectors
     the GPU stage returned.

Each run has exactly one completion and metering terminus: postprocess when nothing was handed
off, otherwise the stage it handed off to.

### One merge, one voiceprint interface

- **Speaker assignment** has one implementation, `transcription/speaker_assigner.py`
  `assign_speakers(..., granularity="word" | "segment")`, used by the GPU stage, the cloud task
  and the post stage. Segment-timed models are merged at segment granularity, so a speaker
  change inside a segment is not detected (the plan reports this as a warning).
- **Voiceprints** go through `services/voiceprint_extractor.py`:
  `extract(AudioSource(bucket, key, stream), turns) -> Voiceprints` (256-d pyannote
  community-1 vectors per speaker), computed by `ot-engine`'s `Embed` call, which reads the
  stored recording itself. A moved segment re-embeds both speakers from their current
  segments through the same call.

### Per-file provenance

Every stage that completes a step records which provider and model ran it and where, through
one writer, `services/file_provenance.py` `record_stage` (stored in
`media_file.processing_provenance`). One reader, `services/file_provenance_view.py`
`build_processing_steps`, serves it as `processing_steps` on the file detail and file status
endpoints. Files processed before recording began are shown as not recorded, never guessed.

### Lite deployments

`deploy/compose/docker-compose.lite.yml` sets `DEPLOYMENT_MODE=lite` on every service and scales both GPU
workers (`celery-worker`, `celery-worker-gpu-scaled`) to `replicas: 0`. The plan therefore
never schedules local transcription or this server's speaker detection there: those choices are
refused with a fixed sentence (`local_asr_unavailable`, `local_diarization_unavailable`, or
`automatic_needs_speaker_provider` for Automatic with a text-only model) before any task is
published. Cloud transcription and cloud speaker detection run on `cloud-asr`, and voiceprints
are still computed locally by the voiceprint stage on `cpu`.

### Pipeline Benefits
- **GPU never idles**: While GPU processes file N, CPU preprocesses file N+1
- **Batch efficiency**: For 1000+ files, CPU queue (concurrency=8) prepares multiple files ahead
- **Error isolation**: Postprocess failures don't lose transcription data (segments already saved)
- **No GPU held for cloud work**: cloud transcription and cloud speaker detection run on `cloud-asr`

### Error Handling
- Each stage has its own error handler for status updates
- A chain-level `link_error` callback (`on_pipeline_error`) ensures cleanup even if a task's internal handler fails
- Temp audio is always cleaned up (in `finally` block)

## Speaker Index Architecture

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

OpenSearch speaker indices use an alias-based architecture for zero-downtime version upgrades:

- **`speakers_v3`**: Concrete index, 512-dim embeddings (pyannote/embedding, 0.5.x and earlier)
- **`speakers_v4`**: Concrete index, 256-dim embeddings (WeSpeaker, 0.6.x)
- **`speakers_v5`**: Concrete index of 0.7.0 and later; voiceprints computed by the engine (see [Speaker index aliases](./speaker-index-aliases.md))
- **`speakers`**: OpenSearch alias pointing to the active versioned index

Migration between versions uses atomic alias swaps — no data copying required. The alias is created automatically on startup via `migrate_to_alias_based_indices()`.

## Embedding Consistency Self-Healing

The system includes automatic repair for speaker embedding inconsistencies:
- Detects mismatches between database speaker records and OpenSearch embeddings
- Runs every 10 minutes under a run lease: the check renews it while it detects and dispatches, each repair batch renews it per file, and only the batch that finishes the run releases it, so a running repair is never restarted. A run that stops renewing (crashed or stopped) loses the lease after 2 hours
- Each repair batch carries only its own files' speakers (at most 25 files and 400 speakers), so a large library cannot fill Redis with repair messages
- Files that failed to repair are left out of scheduled checks for 24 hours; a manual Repair retries them
- Repairs orphaned, missing, or stale embeddings automatically
- Triggered on startup and via admin UI

## Database Management

All schema changes use **Alembic migrations** exclusively:
- The database is bootstrapped entirely through Alembic (there is no SQL bootstrap file)
- Dev runs migrations on backend startup; production runs them in the one-shot `migrate` service before the backend starts
- Idempotent SQL (`IF NOT EXISTS`) for safety
- Detection of the schema version of an existing, untracked database lives in `app/db/migrations.py` (`_detect_schema_version()`), over the per-era probes and ladder in `app/db/schema_detect/`

## Architecture Design Decisions

### Protocol-Based Interfaces

Where a service needs a seam for testing, it depends on a small Python `Protocol` defined beside its consumer (for example `SearchClient` in `app/services/chat/aggregation_queries.py`) rather than on a concrete client. There is no central interfaces module.

### Celery queues

```mermaid
flowchart LR
    Redis[(Redis Broker)] --> gpu & cloud_asr & cpu & download & nlp & embedding & utility & redaction

    subgraph gpu["gpu (concurrency=1)"]
        g1[Local Whisper transcription]
        g2[Speaker detection on this server]
    end

    subgraph cloud_asr["cloud-asr"]
        c1[Cloud transcription]
        c2[Cloud speaker detection]
    end

    subgraph cpu["cpu (concurrency=8)"]
        p1[Audio preprocessing]
        p2[Postprocessing]
        p3[Voiceprint stage]
    end

    subgraph download["download (concurrency=5)"]
        d1[yt-dlp downloads]
        d2[URL media fetch]
    end

    subgraph nlp["nlp (concurrency=4)"]
        n1[LLM summarization]
        n2[Speaker identification]
    end

    subgraph embedding["embedding (concurrency=1)"]
        e1[Speaker embedding migration]
        e2[Consistency repair]
    end

    subgraph utility["utility (CPU worker)"]
        u1[Search reindexing]
        u2[Waveform generation]
        u3[Cleanup tasks]
    end

    subgraph redaction["redaction (concurrency=2)"]
        r1[PII / toxicity detection]
        r2[Span caching]
    end
```

Tasks are separated into queues by resource type to prevent resource contention:

| Queue | Concurrency | Why Separate |
|-------|-------------|--------------|
| `gpu` | 1 | GPU memory is exclusive; concurrent GPU tasks cause OOM |
| `cloud-asr` | 16 (`CLOUD_ASR_CONCURRENCY`) | Network-bound cloud transcription and cloud speaker detection, no GPU needed |
| `cpu` | 8 | CPU-bound preprocessing, postprocessing and the voiceprint stage should not block GPU |
| `download` | 5 | Network-bound downloads with rate limiting |
| `nlp` | 4 | LLM API calls are network-bound, separate from transcription |
| `embedding` | 1 | Speaker embedding migration, consistency repair and reindexing (worker hostname `search-indexer`) |
| `utility` | shares the CPU worker's 8 | Maintenance tasks, error handlers, cleanup, waveforms |
| `redaction` | 2 | PII / toxicity / profanity detection on a dedicated CPU service; isolates the redaction ML models from the GPU worker |

Three more queues: `engine` (the `transcription.engine_job` task that holds the engine's gRPC stream open; I/O-bound, consumed by the cloud-asr worker), `voiceprint-upgrade` (the voiceprint upgrade's continuation, consumed by the CPU worker) and the default `celery` queue (drained by the NLP worker). That makes eleven declared in `CeleryQueues` in `backend/app/core/queues.py`, the single source of truth.

Besides the workers, `docker-compose.yml` also runs `celery-beat` (the scheduler for periodic tasks), `flower` (worker monitoring), `migrate` (the one-shot database migration that runs before the backend in production), `docs` (this documentation site) and `ot-engine`, the Rust engine that serves speaker detection and voiceprint embedding (and search embeddings). The engine is a service in `docker-compose.yml`, in every stack, with its GPU reservation in `deploy/compose/docker-compose.engine-gpu.yml` and no fallback: a missing or unready engine fails jobs visibly.

This separation ensures GPU workers are never blocked waiting for a download to complete, and CPU-intensive postprocessing does not compete with GPU transcription for worker slots.

#### Content Redaction Service

Content redaction (PII, profanity, and toxicity moderation) runs on the dedicated `celery-redaction` CPU service following a **detect-once / cache-forever** model. Detection runs exactly once per transcript on this worker, which loads no model: it sends the segments to the engine's `Text.DetectPii` (the Rust ports of Presidio and spaCy `en_core_web_sm`, plus GLiNER when enabled) and `Text.Classify` (toxic-bert / multilingual XLM-R) at the bulk admission class. The resulting spans are cached on `transcript_segment.redactions` and `transcript_segment.toxicity`, so detection never re-runs unless segment text is edited or an admin upgrades a model.

Masking itself is a **read-time transform** (`services/redaction/spans.py:apply_redactions`) applied at every display and export surface (API formatting, subtitle/SRT/VTT/TXT exports, and redact-before-LLM). The full original transcript is always retained in the database; enabling/disabling redaction, changing categories, style, custom words, or the allowlist only changes how the cached spans are rendered — never the stored text.

## Deployment Models

- Development: docker-compose with hot reload (Vite dev server)
- Production: docker-compose with NGINX reverse proxy, CSP headers
- Offline: Airgapped deployment with pre-cached models
- Cloud: AWS/GCP/Azure with GPU instances
- Lite: cloud-only transcription and speaker detection, no GPU required; voiceprints are still computed locally on CPU

See [Deployment Variants](../installation/deployment-variants.md) for what each image can run.

## Next Steps

- [Deployment Variants](../installation/deployment-variants.md)
- [Contributing](./contributing.md)
- [Docker Compose Installation](../installation/docker-compose.md)

## Response cache: lifetimes and manual invalidation

### Overview

OpenTranscribe uses a two-tier caching system:
1. **Backend Redis Cache** - Server-side API response caching
2. **Frontend In-Memory Cache** - Client-side response caching (60s TTL for status)

### Cache Invalidation Flow

```text
Database Change
    ↓
Backend Service (normal code path)
    ↓
Redis Cache Invalidation
    ↓
WebSocket Notification → cache_invalidate
    ↓
Frontend Receives Notification
    ↓
Frontend Clears In-Memory Cache
    ↓
Next API Call Gets Fresh Data
```

### When Cache Doesn't Invalidate

**Problem:** Direct database changes (SQL, Python scripts) bypass the service layer.

**Symptoms:**
- UI shows old data after database update
- Browser refresh doesn't help (frontend cache still has stale data)
- API returns correct data, but frontend shows cached version

**Solution:** Manually trigger cache invalidation after direct DB changes.

---

### Manual Cache Invalidation Methods

#### Method 1: Backend Python (After DB Scripts)

```python
# Add this after any direct database modification
from app.services.redis_cache_service import redis_cache

# Invalidate specific scope
redis_cache.invalidate_user_files(user_id)  # Files + status
redis_cache.invalidate_tags(user_id)         # Tags
redis_cache.invalidate_speakers(user_id)     # Speakers

# Or nuclear option
redis_cache.invalidate_all_for_user(user_id)

# Then send WebSocket notification to frontend
import asyncio
from app.api.websockets import send_notification

async def notify():
    await send_notification(
        user_id=user_id,
        notification_type='cache_invalidate',
        data={'scope': 'all'}
    )

asyncio.run(notify())
```

#### Method 2: Browser Console (User-Facing)

```javascript
// Open DevTools (F12), paste in Console:

// See current cache stats
window.__cacheStats && window.__cacheStats();

// Force cache clear and refresh
window.dispatchEvent(new CustomEvent('cache-invalidated', { detail: { scope: 'all' } }));

// Wait 2-3 seconds, then hard refresh
location.reload(true);
```

#### Method 3: API Endpoint (Admin)

Create an admin-only cache invalidation endpoint:

```python
@router.post("/admin/cache/invalidate")
async def invalidate_cache(
    user_id: Optional[int] = None,
    scope: str = "all",
    current_user: User = Depends(get_current_super_admin)
):
    """Manually trigger cache invalidation (admin only)."""
    from app.services.redis_cache_service import redis_cache

    if user_id:
        if scope == "all":
            redis_cache.invalidate_all_for_user(user_id)
        elif scope == "files":
            redis_cache.invalidate_user_files(user_id)
        # ... other scopes

        # Notify frontend
        await send_notification(
            user_id=user_id,
            notification_type='cache_invalidate',
            data={'scope': scope}
        )

        return {"status": "ok", "message": f"Invalidated {scope} cache for user {user_id}"}

    return {"status": "ok", "message": "Cache invalidated"}
```

---

### Cache TTLs

**Backend Redis:**
- Tags: 5 minutes
- Speakers: 5 minutes
- Metadata: 5 minutes
- Files: 2 minutes
- Status: 1 minute

**Frontend In-Memory:**
- Tags: 5 minutes
- Speakers: 5 minutes
- Metadata: 5 minutes
- Files: 2 minutes
- Status: **60 seconds** (shortest - updates frequently)

**Note:** Status cache is intentionally short because file status changes frequently during processing.

---

### Automatic Invalidation (Normal Code Path)

These service methods automatically invalidate cache:

**File Operations:**
- `create_media_file()` → invalidates files, status
- `update_media_file_status()` → invalidates files, status
- `delete_media_file()` → invalidates files, status, tags, speakers

**Tag Operations:**
- `add_tag()` → invalidates tags
- `remove_tag()` → invalidates tags

**Speaker Operations:**
- `update_speaker()` → invalidates speakers
- `merge_speakers()` → invalidates speakers

**Always use service layer methods** instead of direct database updates to ensure cache invalidation happens automatically.

---

### Debugging Cache Issues

#### Check Redis Cache

```bash
# See all cache keys
docker exec opentranscribe-redis redis-cli -a "PASSWORD" KEYS "cache:*"

# Clear all cache (nuclear option)
docker exec opentranscribe-redis redis-cli -a "PASSWORD" DEL $(docker exec opentranscribe-redis redis-cli -a "PASSWORD" KEYS "cache:*")
```

#### Check Frontend Cache

```javascript
// Browser console
window.__cacheStats && window.__cacheStats();
// Output: Cache: 5 entries, 23 hits, 12 misses (65.7%)
```

#### Force Fresh API Call

```javascript
// Browser console - bypass cache completely
fetch('/api/my-files/status', {
  headers: {
    'Authorization': `Bearer ${localStorage.getItem('token')}`,
    'Cache-Control': 'no-cache'
  }
}).then(r => r.json()).then(console.log);
```

---

### Common Scenarios

#### Scenario 1: Bulk Status Update Script

```python
# Bad - cache not invalidated
for file in files:
    file.status = FileStatus.ERROR
db.commit()

# Good - cache invalidated
from app.services.files.file_status import update_media_file_status
for file in files:
    update_media_file_status(db, file.id, FileStatus.ERROR)
```

#### Scenario 2: Manual Database Fix

```python
# After direct SQL changes
from app.services.redis_cache_service import redis_cache
redis_cache.invalidate_all_for_user(1)  # User 1

# Send WebSocket notification
import asyncio
from app.api.websockets import send_notification

asyncio.run(send_notification(
    user_id=1,
    notification_type='cache_invalidate',
    data={'scope': 'all'}
))
```

#### Scenario 3: Frontend Shows Stale Data

**User reports:** "I deleted a file but it still shows in the list"

**Quick fix:**
1. Open DevTools (F12)
2. Run: `window.dispatchEvent(new CustomEvent('cache-invalidated', { detail: { scope: 'all' } }));`
3. Wait 2 seconds
4. Hard refresh (Ctrl+Shift+R)

**Permanent fix:** Find why the delete operation didn't invalidate cache (check service layer).

---

### Best Practices

1. ✅ **Use service layer methods** - They handle cache invalidation automatically
2. ✅ **After direct DB changes** - Always manually invalidate cache
3. ✅ **Test cache behavior** - Verify invalidation works for new features
4. ❌ **Don't rely on TTL alone** - Actively invalidate when data changes
5. ❌ **Don't clear entire Redis** - Use scoped invalidation (user_id specific)
