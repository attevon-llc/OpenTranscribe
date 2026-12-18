# Caching rule

Detail moved out of `backend/app/core/CLAUDE.md`.

**Cache only where invalidation is provable; where it is not, say why.** A TTL alone is not an
invalidation: it bounds staleness, it does not make an answer correct. The existing cache keys on a
corpus version so a change makes old entries unreachable instead of waiting out the TTL. Do not add
another without naming what invalidates it.

**Never cache across requests a value downstream of a policy that can change underneath it**
(issue #920). Three planes:

- **redaction config** (`resolve_effective_config`): a value masked for one caller is not what
  another should see, and an admin tightening the policy must take effect at once;
- **quarantine / takedown state** (`services/files/file_availability.py` `available_pred`,
  `services/takedown/takedown_service.py`): a cached hit re-serves a file an admin just removed
  (#818 reopened);
- **permission / share scope** (`get_accessible_file_ids_subquery`): a revoked recipient must not
  keep reading from a cache.

The privacy policy (`services/privacy/policy.py`) belongs with these: its layers hide voiceprint and
gender data, and its only cross-request cache is the documented few-second write backstop.

**Request-scoped memos are safe** (one request or one task step; nothing outlives the write that
would invalidate it): `PrivacyView`, resolving `resolve_effective_config` once per request. Cache
freely where the value does not depend on policy: pure computation, process-lifetime configuration,
model and tokenizer handles, static lookups, and keys that are a fingerprint provably covering every
input.

**Every cross-request cache states three things** in its docstring: (1) its invalidation signal;
(2) what makes that signal complete (every write that changes the answer emits it); (3) **where in
the write path the signal is emitted**. `update_file_access_index` is asynchronous, so bumping the
chat corpus version at the share revocation endpoints would invalidate while the ACL rewrite is
still in flight: the next query would miss, re-read the not-yet-rewritten index and re-cache revoked
content for a fresh TTL. A correct signal emitted before the write it describes makes things worse.
The bump therefore sits after the rewrite's `update_by_query` loop. Each new cache also needs a test
showing the invalidating event really invalidates (not only that a hit returns), and no cache goes
on a redaction, quarantine or share-scope path without a tested invalidation covering all three.

## Existing caches

- The search response cache (`services/search/search_cache.py`) was **removed** (concurrency audit
  L8): its key used the one global corpus version, so any write emptied it, and invalidation was not
  provable (Redis down fell back to TTL-only; a summary regeneration bumped nothing). Reasoning is in
  `services/search/hybrid_search_service.py`'s module docstring.
- `services/chat/retrieval_cache.py` (Redis key `chat:corpus:version`): `corpus_version()` is in
  every key; `bump_corpus_version()` is the only invalidation. Callers: chunk indexing/deletion
  (`services/search/indexing_service.py`, `services/search/indexing/chunk_plane.py`), the ACL rewrite
  (`tasks/search/search_file_field_tasks.py`, after its `update_by_query` loop), rename propagation
  (`tasks/search/rename_propagation_task.py`), takedown (`services/takedown/takedown_service.py`) and
  collection changes (`api/endpoints/media_collections/media_collections.py`). The key is deliberately
  ACL-blind (module docstring); a share revocation is covered only by that ACL-rewrite bump. Not
  provable: the counter is global and best-effort (a failed bump or Redis outage leaves a stale entry
  up to the TTL; the bump never raises).
