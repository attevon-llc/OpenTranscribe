# app/services/search — transcript chunk indexing + hybrid/neural search

## ⚠️ Cosine scores: OpenSearch `cosinesimil` is NOT raw cosine

Every kNN field maps `"space_type": "cosinesimil"` with `engine: lucene` (`index_schema.py` for the chunks index;
`services/opensearch_service/repair.py` and `indices.py` for the speaker indices). Lucene returns **`(1 + cosine) / 2`**:

```python
raw_cosine = 2.0 * hit["_score"] - 1.0
```

Skipping this silently produces plausible-but-wrong similarity numbers (thresholds drift instead of failing). Any new kNN
read must convert, through the named functions in `app/utils/cosine_space.py`, never open-coded. The existing conversion
sites are all in the speaker/voiceprint plane (`services/opensearch_service/{matching,profiles,clusters}.py`,
`services/speaker_matching/`, `services/speakers/{profile_embedding_service,similarity_service}.py`), none in this package.
Transcript search ranks by **RRF**, a rank-fusion score: never treat `relevance_score` as cosine.

**The conversion applies to WRITES too (#674).** A threshold sent *into* OpenSearch (`min_score`, any score-space filter)
needs the inverse, `opensearch_score = (1 + raw_cosine) / 2`; a read-site audit cannot find a bad write (`min_score=0.75`
once admitted everything at raw cosine >= 0.50 and a profile assignment was written `verified=True`). The one `min_score`
write today is `services/speakers/similarity_service.py` (parameter `min_raw_cosine`); every other kNN caller filters in
Python after converting.

## Purpose

The transcript-chunk search plane: chunk -> index -> query. The **speaker/voiceprint** plane is separate
(`services/opensearch_service/`: alias `speakers` -> `speakers_v5` 256d with a `_meta` model fingerprint; legacy
`speakers_v3`/`_v4` only until the voiceprint upgrade deletes them; `core/embedding_models.py`).

**Every write to the speaker plane passes the privacy write backstop (#1280):** a NEW function that writes a speaker,
profile or cluster embedding document must call `services/privacy/policy.assert_voiceprint_write_allowed(user_id,
organization_id)` itself (callers are Celery tasks planned before a switch may have flipped; per-file consent is re-read
fresh; a resolver or storage error denies). Deleting those documents is the purge, never a side effect of a switch. The
chunk plane carries no voiceprint and is not gated. Detail: `backend/app/services/search/notes/speaker-write-backstop.md`.

## Key files

- `chunking_service.py` — `chunk_transcript_by_speaker_turns` (admin settings `search.chunk_target_words` 200 /
  `search.chunk_overlap_words` 40 via `chunking_settings.py`; batch callers resolve once and pass `ChunkParams`;
  `chunking_provenance.py` records them per build, #1384). Two invariants were each broken once (#448, #449):
  - **Size is measured with `count_words`, never `str.split()`** (CJK/Thai have no spaces: a 10,000-character Chinese
    transcript read as one word and became one chunk). Slice chunk text from the ORIGINAL string via `_word_spans`;
    never `" ".join(...)`.
  - **Sentences come from the engine only** (`Text.Sentences` via `sentence_splitter.split_into_sentences`; rule in
    `engine/crates/ot-engine-text/src/native/punkt/`). **No Python fallback, ever** (a second splitter made the index
    depend on which worker ran, #433/#449); no engine raises `TextUnavailableError`. Pass `language=None` when unknown,
    never `"en"`. Tests use `fake_text_engine`.
- `index_schema.py` (body, `_INDEX_VERSION`: a bump logs a "full reindex" warning, never migrates), `index_admin.py`,
  `pipelines.py`, `plane_queries.py`; `indexing_service.py` + `indexing/` = `TranscriptIndexingService` (see
  `indexing/CLAUDE.md`).
- `fusion.py` — what a fusion strategy IS (`FusionConfig`, pipeline id and body, drift detection).
- `hybrid_search_service.py` — `HybridSearchService.search`, the only query path (its docstring lists the sibling
  modules). Query syntax: `backend/app/services/search/notes/query-syntax.md`. Synonyms and `content_<lang>` fields:
  `backend/app/services/search/notes/synonyms-and-language-fields.md`. Relevance arms (`relevance_arms.py`, `file_rerank.py`; default off):
  `backend/app/services/search/notes/relevance-arms.md`. Totals, over-fetch cap, `pagination_depth`, in-file PIT cursor (#1076): `backend/app/services/search/notes/speed-and-limits.md`.
- `snippet_redaction.py` — read-time masking of snippets.
- `ml_model_service.py` — `OpenSearchMLModelService`, over `ml_model_host.py` with mixins `ml_model_registration.py`
  (admin action only), `ml_model_deployment.py`, `ml_ingest_pipelines.py`. The client is owned only by
  `ml_model_service`: mixins must never import `get_opensearch_client`, or tests patching it stop working.
  `settings_service.py` (DB-backed model + dimension), `tenant_scope.py`.
- `embedding_provenance.py`, `model_switch.py` (the whole model switch plus the ONE reindex fan-out loop),
  `reindex_scope.py`, `reindex_cancel.py`: see `backend/app/services/search/notes/reindex-and-model-switch.md` (a reindex is corpus-wide; a failed index must not report success). A voiceprint switch resyncs speaker labels in the index: `backend/app/services/search/notes/speaker-label-in-index.md`.

## Rules

- **Versioned indices, one family per vector space (#1232, #978):** a tenant reads `space_routing.resolve(org).read_alias`
  (never bare `read_alias()`), bulk-writes its family's write alias, deletes/counts/rewrites via `all_alias()`, `mget`s a
  concrete index (`test_chunks_index_read_write_discipline.py`; `services/embeddings/CLAUDE.md`). A tenant changes space by
  a tenant move (rebuild engine, no freeze): `backend/app/services/search/notes/tenant-move.md`.
- Neural search is on by default (`OPENSEARCH_NEURAL_SEARCH_ENABLED=true`); default model `all-MiniLM-L6-v2` (384d). Tiers
  in `core/embedding_models.py:OPENSEARCH_EMBEDDING_MODELS`; offered list and why: `backend/app/services/search/notes/embedding-models.md`. Nothing
  downloads models any more (v0.8.0): the engine embeds, the ML Commons model is only ever ADOPTED.
- Startup (`app/startup/warmups.py`) runs `neural_bootstrap.ensure_neural_search_bootstrap` (engine provider: parity
  check, re-run while the engine cannot answer: `unavailable` is no verdict, a chunk write waits, never text-only:
  `neural_bootstrap_gate.py`; `SEARCH_EMBEDDING_PROVIDER=opensearch` adopts the cluster's model). Model id: SystemSettings `search.opensearch_model_id`.
- **Every query ANDs in `tenant_scope.org_filter_clauses(organization_id)`** (personal scope = `must_not exists
  organization_id`). That includes the legacy `transcripts` index (#1027): `index_transcript` takes a required
  `organization_id`; old documents get the stamp on reindex; `opensearch_service/indices.py:ensure_transcript_tenant_mapping`
  adds the mapping additively (#1115; run the backfill after that deploy).
- Embeddings come from `SEARCH_EMBEDDING_PROVIDER` (`remote` default, app-side via `indexing/vectors.py`; `opensearch` =
  legacy ML Commons). The semantic leg is built ONLY by `semantic_clause.semantic_clause`; pass `filters=` (ACL INSIDE the
  clause, not a post-filter, #1076).
- **ACL (#1275):** every transcript-plane reader builds its term through `access_filter.access_filter_clause`; a bare
  `{"terms": {"accessible_user_ids": ...}}` in a new reader hides files the rest of the app lets the caller open. It is a
  query-time arm (no reindex on membership change) but needs a fresh `collection_ids` on chunks (`update_file_access_index`).
  Autocomplete/did-you-mean reuse that scope (`collate` must carry it): `backend/app/services/search/notes/assistance.md`.
- **Trash and quarantine are an index field (#1101, #1253):** every per-file document carries `availability`
  (`availability_field.py`). Readers exclude with `must_not terms availability`, never a positive term (old documents have no
  value and must stay visible); every speaker kNN body calls `exclude_unavailable_clause()` with no exemption; writers stamp
  from the row; `availability_stamp.restamp` rewrites in place. Never reintroduce a Postgres-resolved `must_not terms
  file_uuid` list. Full rules: `backend/app/services/search/notes/access-and-availability.md`.
- **Snippets are masked at read time (#86):** the index holds UNREDACTED text, so `_redact_snippets` masks per reader
  (`snippet_redaction.mask_snippets`); the highlight tags make that non-obvious: `backend/app/services/search/notes/snippet-masking.md`.
- Fusion is selectable per request, threaded to four attach sites and never re-read from settings; `_verified_pipelines` is a
  set; no response cache. **MEASURED: RRF stays** (#363): `backend/app/services/search/notes/fusion.md`. Fusion knobs, `SEARCH_HYBRID_MIN_SCORE`,
  `SEARCH_SEMANTIC_*`, `SEARCH_NEURAL_BATCH_SIZE` and index topology stay env-only (#566); chunk size and overlap are admin
  settings (`app/core/CLAUDE.md`).
- **Index v6 = three planes in one index** (`_INDEX_VERSION` 6, from `services/ingest_artifacts/index_mapping.TARGET_INDEX_VERSION`):

  | plane | `doc_type` | `_id` | `chunk_index` |
  |---|---|---|---|
  | transcript chunk | `chunk` (absent before v6) | `{uuid}_{n}` | `n` |
  | digest section | `digest` | `{uuid}_digest_{n}` | `-1-n` |
  | summary leaf (#963) | `summary` | `{uuid}_summary_{n}` | `SUMMARY_CHUNK_INDEX_BASE - n` |

  Import the shape from `ingest_artifacts/index_mapping.py`, never restate it. **Four predicate builders and the wrong one is
  silent:** `chunk_plane_query`, `digest_plane_query`, `summary_plane_query`, `file_plane_query` (every plane: deletion and
  rebuild). The summary plane's source of truth is `media_file.summary_data`, never OpenSearch; masking is query-time under
  the REQUESTING user's policy; chat never sees it. The compat arm (documents with no `doc_type`) is mandatory
  (`test_chunk_plane_compat_arm.py`). ACL and tenant rewrites must REACH digests (a leak otherwise). Search does not return
  digests. The neural pipeline embeds `embedding_text`, not `content`; the measured window is 128 wordpieces. Everything:
  `backend/app/services/search/notes/index-v6-planes.md`.

## How it connects

Written by `app/tasks/search/search_indexing_task.py` and `app/tasks/search/reindex_task.py`; chunks deleted by
`services/privacy/opensearch_erasure.py` (`_erase_transcript_chunks`). Queried from `app/api/endpoints/search/search.py`.

## Traps

Full text with the measurements: `backend/app/services/search/notes/query-and-index-gotchas.md`.

- **Do NOT add `aggs` to the collapsed hybrid body** (OpenSearch 3.4 throws in `score-ranker-processor`); `total_files` comes from the BM25 backfill (`search_totals.py`).
- RRF + collapse strips inner-hit highlights: keep `_detect_keyword_match_fallback` / `_generate_synthetic_snippet`; `hybrid_highlight.py` re-highlights the page.
- Keyword (BM25-only) search does NOT send `collapse.inner_hits` (#1064): that fixed cost made it 0.4-2 s; the split path highlights only the displayed page.
- **Every matching file must be reachable by paging (#1078, #1079):** paginate client-side only; hybrid ALWAYS backfills keyword files below the fused head; size the fused window as for page 1 on every page (`tests/integration/test_search_completeness_opensearch.py`).
- Relevance sorts cannot mix `_score` with other sorts; non-relevance sorts take `_search_with_two_phase`.
- **Nothing deletes the live index to change it:** a model switch or schema bump is a rebuild plus atomic alias swap with a rollback window (`chunk_rebuild.py`).
- Availability and index/pipeline checks are cached in module globals behind `_state_lock`; the infra cache holds a SET of verified pipeline ids. Tests reset with `tests.helpers.reset_search_infrastructure_state()` and `hybrid_search_service.reset_neural_search_state()`.
- `SEARCH_RRF_RANK_CONSTANT` defaults to 30 (`core/config.py`). Search and ingest pipelines self-heal on drift (processor list shape too); a `field_map` change still needs a reindex.
- A field rewrite acts on `version_conflicts` (`reindex_dispatch.requeue_after_version_conflicts`).
- **Every delete AND targeted rewrite of the chunks index goes through `chunk_plane_query`** (#400, #405); `extra_filters=` narrows within the plane.
- **The prune's gate is an `mget`, never a `count`** (#435): a `count` is a search and sees only refreshed data, so a quick second index orphaned the tail permanently (the tail survived 11 of 12 pairs). Refreshing before the gate costs 23-44% of a full reindex; `delete_by_query` has the same visibility limit; two overlapping index calls for one file are still not serialised.
- **Chunk docs snapshot `speaker` / `speakers` / `title`; renames must be propagated** (#405) through `app/tasks/search/rename_propagation_task.py` (`dispatch_speaker_rename`), which also bumps the chat corpus version.
- **A closed index heals by reopening, never by rebuilding:** `opensearch_service.repair.reopen_index` is the only close/reopen (reopens even when the close raised); `index_health.check_and_repair_chunks_index` tries it first and re-embeds the corpus only for real corruption.
