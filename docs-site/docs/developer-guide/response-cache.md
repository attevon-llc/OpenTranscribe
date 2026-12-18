---
title: Response cache
description: The two cache tiers (Redis on the backend, memory in the browser), their lifetimes, and which code paths invalidate them.
---

OpenTranscribe caches API responses in two tiers. Both are keyed per user and both are
dropped by a push from the backend when data changes. For what to do when a cache is stale,
see [Response cache: debugging and manual invalidation](./response-cache-debugging.md).

1. **Backend Redis cache** (`app/services/system/redis_cache_service.py`, singleton
   `redis_cache`): a cache-aside layer in front of PostgreSQL. Keys are
   `cache:tags:{user_id}`, `cache:speakers:{user_id}`, `cache:metadata:{user_id}`,
   `cache:files:{user_id}:{hash}`, `cache:status:{user_id}` and `cache:collections:{user_id}`.
2. **Frontend in-memory cache** (`frontend/src/lib/api/apiCache.ts`): a per-tab map with its
   own TTLs.

If Redis is unreachable the service stops dialling it for 30 seconds and every call behaves as
a cache miss, so an outage slows requests but never fails a write.

## Invalidation flow

```text
Database change
    ↓
Service or endpoint calls redis_cache.invalidate_*()
    ↓
Matching cache:* keys deleted (SCAN, never KEYS)
    ↓
cache_invalidate frame published on the websocket_notifications channel
    ↓
Browser (lib/websocket/frameRouting.ts) drops the named scope in apiCache
    ↓
"cache-invalidated" window event, then the next API call fetches fresh data
```

The frame carries `{"scope": ...}`. A frame with no scope means `all`. Because the Redis
helpers push the frame themselves, a backend change needs no separate notification step.

## Lifetimes

| Scope | Backend Redis | Browser |
|---|---|---|
| Tags, speakers, metadata, collections | 5 minutes | 5 minutes |
| Files | 2 minutes | 2 minutes |
| Status | 1 minute | 1 minute |
| Groups, owners | not cached in Redis | 5 minutes |
| Shares | not cached in Redis | 2 minutes |
| Shared collections | not cached in Redis | 3 minutes |

The values are `TTL_*` in `redis_cache_service.py` and `CacheTTL` in `apiCache.ts`. Status is
the shortest because it changes constantly while a file is processing.

## What invalidates for you

The invalidation helpers are `invalidate_user_files` (file listings and status),
`invalidate_tags`, `invalidate_tags_global` (every user's tag list, no push),
`invalidate_speakers` and `invalidate_all_for_user`. They are called from the code paths that
write the data, for example file deletion in `api/endpoints/files/crud.py`, speaker edits and
merges in `api/endpoints/speakers/`, and speaker processing in
`tasks/transcription/speaker_processor.py`. Per-file changes such as auto-labelling send a
`cache_invalidate` frame with `scope: files` and the file id
(`send_file_cache_invalidation`).

Always change data through these paths. A direct SQL statement or a one-off script bypasses
them and leaves both tiers stale until the TTL runs out.

## Rules of thumb

- Use the service layer or endpoint code so invalidation happens with the write.
- After a direct database change, invalidate by hand, scoped to the affected user.
- Test invalidation for every new cached resource.
- Do not rely on the TTL alone, and do not flush all of Redis: it also carries the Celery
  broker.
