---
title: "Response cache: debugging and manual invalidation"
description: Invalidate and inspect the Redis and browser caches after a direct database change or when the UI shows stale data.
---

Background and lifetimes are on [Response cache](./response-cache.md). This page covers the
case where a change bypassed the code paths that invalidate: a direct SQL fix, a script, or a
write that forgot to call the helper.

**Symptoms:** the UI shows old data after a database update, a browser refresh does not help
(the API answers from Redis, or the page restores the in-memory copy), but the data is right
when read straight from PostgreSQL.

## Invalidate from Python

Run it in the backend container (`./opentr.sh shell backend`):

```python
from app.services.system.redis_cache_service import redis_cache

user_id = 1
redis_cache.invalidate_user_files(user_id)   # file lists and status
redis_cache.invalidate_tags(user_id)
redis_cache.invalidate_speakers(user_id)
redis_cache.invalidate_all_for_user(user_id)  # every cache:*:{user_id} key
```

Each helper also publishes the `cache_invalidate` frame, so open browsers drop their own copy.
Keep the scope to one user. There is no admin API endpoint for this.

## Fix a bulk script

```python
# Wrong: the cache is not invalidated
for file in files:
    file.status = FileStatus.ERROR
db.commit()

# Right: goes through the service that invalidates
from app.services.files.file_status import update_media_file_status
for file in files:
    update_media_file_status(db, file.id, FileStatus.ERROR)
```

## Inspect the caches

Redis (the password is the container's `REDIS_PASSWORD`; use `--scan`, never `KEYS`, on an
instance that also carries the Celery broker):

```bash
./opentr.sh shell redis
redis-cli -a "$REDIS_PASSWORD" --scan --pattern 'cache:*'
```

Browser (development builds expose `__cacheStats`):

```javascript
window.__cacheStats && window.__cacheStats();
// Cache: 5 entries, 23 hits, 12 misses (65.7%)
```

To force the browser to drop its copy, dispatch the same event the frame router sends, wait a
moment and reload:

```javascript
window.dispatchEvent(new CustomEvent('cache-invalidated', { detail: { scope: 'all' } }));
```

## Stale list after a delete

A user reports that a deleted file still shows in the list.

1. Dispatch the `cache-invalidated` event above, wait two seconds and hard refresh.
2. For the permanent fix, find why the delete did not call `invalidate_user_files` and add it
   to the write path.
