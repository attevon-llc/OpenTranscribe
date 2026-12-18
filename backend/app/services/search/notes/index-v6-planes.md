# Index v6: three planes in one index (#403 Stage 3, #963)

`_INDEX_VERSION` is **6**, and it is assigned *from*
`services/ingest_artifacts/index_mapping.TARGET_INDEX_VERSION` so the number and the mapping
cannot drift. `transcript_chunks` now holds three kinds of document:

| plane | `doc_type` | `_id` | `chunk_index` |
|---|---|---|---|
| transcript chunk | `chunk` (absent on anything written before v6) | `{uuid}_{n}` | `n` |
| digest section | `digest` | `{uuid}_digest_{n}` | `-1-n` (negative sentinel; `index.sort.field` includes `chunk_index`, and 0 is a real chunk) |
| summary leaf | `summary` (issue #963) | `{uuid}_summary_{n}` | `SUMMARY_CHUNK_INDEX_BASE - n` (a disjoint, more-negative sentinel band; `test_the_sentinel_bands_never_collide`) |

Everything about the shape — the mapping additions, the id scheme, the sentinels, the
`chunk_plane_clause()` / `digest_plane_clause()` / `summary_plane_clause()` helpers,
`build_embedding_text`, `build_digest_documents` and `build_summary_documents` — lives in
`services/ingest_artifacts/index_mapping.py` and is **imported, never restated**. The summary
plane's mapping additions (`summary_key_path` keyword, `summary_leaf_index` integer) landed as
`ADDITIVE_MAPPING_STEPS` step 3 — additive, no `_INDEX_VERSION` bump, no destructive reindex.

- **The summary plane's SOURCE OF TRUTH is `media_file.summary_data` in Postgres, never
  OpenSearch.** `TranscriptIndexingService._index_summary_plane` has no `summary_data`
  parameter — it reads the column itself, on its own session — which is the structural
  anti-regression for #67 (the retired implementation wrote the SAME dict to the column and to
  OpenSearch in one task). The plane is a derived, fully-rebuildable cache, addressed by
  deterministic leaf-ordinal id, never a second store of record.
- **Four predicate builders, and picking the wrong one is silent.** `chunk_plane_query`
  (compat-armed chunk plane — the #400 tail prune, the #405 rename rewrite),
  `digest_plane_query` (digest sections of one file — the digest-orphan prune),
  `summary_plane_query` (summary leaves of one file — the summary-orphan prune, #963), and
  `file_plane_query` (**every** plane — file deletion and the full rebuild in
  `reindex_transcript`). A rebuild that used the chunk-plane predicate would leave the
  digests/summaries of a shorter re-sectioning/re-summarization behind; a delete that used it
  would leave a readable summary of a deleted recording.
- **The summary plane rides the SAME per-file index path as the digest plane, for the identical
  reason (addendum G1).** `index_transcript_chunks` calls `_index_summary_plane` right after
  `_index_digest_plane`, sharing one `base_metadata` dict built once. `delete_transcript_chunks`
  is unqualified (`file_plane_query`), and every rebuild trigger — version bump, model switch,
  maintenance repair, manual reindex — routes through `index_transcript_chunks`; a rebuild that
  regenerated chunks and digests but not summaries would destroy the summary plane permanently.
  A summary is also generated/cleared LATER and independently of the transcript, so it has its
  own light trigger too: the `index_file_summary` Celery task (CPU queue), dispatched from every
  site that mutates `media_file.summary_data` — **always after that write's session has
  committed**, never from inside it.
- **The summary plane is query-time isolated, never chat-visible.** `HybridSearchService._build_filters`
  takes an optional `plane_clause` kwarg; every existing caller keeps the default
  (`chunk_plane_clause()`), and `HybridSearchService.search_summary_plane` is the one caller
  that passes `summary_plane_clause()`. `VERBATIM_DOC_TYPES` stays `(DOC_TYPE_CHUNK,)` — a
  summary is derived, interpretive text and must never surface as if a speaker had said it.
  Chat retrieval (`chunk_retrieval.retrieve_chunks`/`retrieve_digests`) is untouched: neither
  clause it uses matches `doc_type: "summary"`.
- **Summary search stores RAW text; masking is query-time, per leaf, under the REQUESTING
  user's policy** — the same rule the chunk plane follows (`services/search/summary_search.py`,
  `redaction/summary_redaction.mask_summary_leaf`). Index-time masking was rejected: one index
  copy cannot carry N users' policies, and it would make a user's own masked content unfindable
  by them. `unmask_for_local`/`is_local_provider` have no bearing here — this is a display
  surface, not an egress event.
- **The compat arm is mandatory, and for a precise reason.** A bare `term` on `doc_type` is
  not broken by the dynamic mapping (the four values are single lowercase tokens OpenSearch
  3.4 matches fine) — it is broken by **every document already indexed carrying no `doc_type`
  at all**, which makes the #400 prune count return 0 for the whole installed corpus. An
  explicit keyword mapping does nothing for documents written before it existed.
  `tests/unit/search/test_chunk_plane_compat_arm.py` sweeps every function in `app/` that queries
  this index and requires each one to have *decided*; the deliberate exceptions
  (`update_file_access_index`, the tenant backfill, the whole-file orphan sweeps) are an
  allowlist with written reasons, and a stale entry fails.
- **The ACL and tenant rewrites must REACH digests** (addendum G5) — `update_file_access_index`
  keys on `file_id`, the tenant backfill on `file_uuid`, and `build_digest_documents` puts
  **both** on every digest. Excluding them there is a permission leak, not a relevance bug.
  `update_file_access_index` also now calls `chat.retrieval_cache.bump_corpus_version()`
  unconditionally after its `update_by_query` loop — the ACL rewrite reaching the index is not
  enough by itself, because chat's exact-query retrieval cache is ACL-blind and would otherwise
  keep serving an already-cached, now-revoked result for the rest of its TTL. See that module's
  CLAUDE.md for the endpoint-side-bump alternative that was rejected and why.
- **The digest plane is written by `index_transcript_chunks`, not by the coordinator**
  (addendum G1). `delete_transcript_chunks` is unqualified and every rebuild trigger routes
  through it, so a rebuild that regenerated only chunks would destroy the digest tier
  permanently. `_index_digest_plane` calls `ingest_artifacts.generate_file_artifacts` on its
  **own** session; the `source_fingerprint` short-circuit makes an unchanged transcript cost a
  SHA-256, and because the fingerprint covers the *resolved* speaker display name, a rename
  invalidates the row by itself.
- **The neural ingest pipeline embeds `embedding_text`, not `content`.** Every document
  carries it: for a chunk it is `"{title} | {date} | participants: {roster}\n\n{chunk text}"`,
  for a digest section the same header plus the section. That header is the zero-LLM
  contextualization — it is what makes "the logistics team's retro" retrievable when the
  phrase is in the title and in nothing anybody said. BM25 still scores `content`.
  ⚠️ The measured embedding window is **128 wordpieces**, not the 256 the plan assumed
  (`services/ingest_artifacts/sizing.py`), so the header is a real cost: it displaces roughly
  the last 20 words of a 200-word chunk from that chunk's own vector.
- **Search does not return digests; chat reaches them only through its own leg.** `_build_filters`
  carries `chunk_plane_clause()`, so both the search UI and `retrieve_chunks` see the chunk plane
  only. That is deliberate: a digest is derived text, it would render as if a speaker had said
  it, and it would receive **neither** read-time masking treatment (addendum G6). The digest
  leg (`chunk_retrieval.retrieve_digests`, Stage 4) has its own citation shape and masker
  (`chat/redactor.mask_digests`).
