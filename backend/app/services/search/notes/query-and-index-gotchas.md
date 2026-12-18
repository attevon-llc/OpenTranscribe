# Query and index gotchas (full text)

- **Do NOT add `aggs` to the collapsed hybrid body** (grep "Do NOT add" in `services/search/collapse_bodies.py`):
  OpenSearch 3.4 throws `ArrayIndexOutOfBoundsException` in `score-ranker-processor` when
  cardinality aggs meet hybrid + collapse + RRF. `total_files` comes from the backfill's BM25 request instead (`services/search/search_totals.py`).
- RRF + collapse **strips inner-hit highlights**: keep `_detect_keyword_match_fallback` and
  `_generate_synthetic_snippet`; `services/search/hybrid_highlight.py` re-highlights the page (#1076 SQ-H, its docstring).
- **Keyword (BM25-only) search does NOT send `collapse.inner_hits` (#1064).** OpenSearch runs
  inner hits as one sub-search per collapsed group, and each one rewrites the fuzzy clauses and
  sets up the highlighter again. That fixed cost multiplied by the 200-group over-fetch made
  keyword search 0.4-2.0 s on a 2,000-chunk index, where a minimal `match` took 2-6 ms and
  neural took ~100 ms. `profile: true` doesn't show it: the shard query and fetch come to ~60 ms,
  and the rest of `took` is the unprofiled expand phase. `_execute_split_bm25_collapse` instead
  sends the collapse without inner hits, then one `terms` + `top_hits` agg for the segments, and
  `_hydrate_page_highlights` highlights **only the displayed page**. The page is byte-identical
  to the single-request body (`tests/integration/test_keyword_search_latency_opensearch.py`
  proves this and gates the latency). Two consequences: every hit of that body counts as a
  keyword match without needing a highlight (`assume_keyword_match`), and an empty query (a
  `match_all` browse) still takes the single-request path. The hybrid backfill runs split too.
  The hybrid, neural, fallback and two-phase bodies still use inner hits.
- **Every matching file must be reachable by paging (#1078, #1079).** Three rules, each learned
  from a bug. `tests/integration/test_search_completeness_opensearch.py` pages through every
  result set and fails on the first file that is missing or shown twice.
  - Pagination is cut **client-side only**. A BM25 non-relevance sort used `from`/`size=page_size`
    as well, so the one-page response got paged a second time and page 2+ came back empty.
  - Hybrid **always** backfills keyword files the fused window missed, below the hybrid-ranked
    head. The window is ~200 *chunks*, not files. It used to backfill only when the window held
    less than one page, and then 43 of 165 keyword-matching files were reachable.
  - The fused window is sized as for **page 1 on every page**. If it grew with the page number,
    deep pages pulled tail files into the head and moved every page boundary, so some files
    appeared twice and others never. The backfill's BM25 window may grow, because its order is
    stable as it grows.
- Relevance sorts can't mix `_score` with other sort criteria under the pipeline; non-relevance
  sorts therefore take the `_search_with_two_phase` path (hybrid aggs → BM25 collapse per page).
- **Nothing deletes the live index to change it**: a model switch or schema bump is a rebuild
  plus an atomic alias swap with a rollback window (`services/search/chunk_rebuild.py`); see the notes file.
- Availability (`hybrid_search_service`) and index/pipeline (`search_infra`) checks are cached in
  module globals, each behind its module's `_state_lock`. The infra cache needs **no** reset after
  an index recreation (the index stays present and pipelines are cluster-level). Tests that
  repoint index names or stub the existence checks clear it with
  `tests.helpers.reset_search_infrastructure_state()`; `hybrid_search_service.reset_neural_search_state()`
  still applies to the availability cache (neural-failure TTL is only 30 s, success 120 s).
  **The infra cache holds a SET of verified pipeline ids**, not a flag — see below.
- `SEARCH_RRF_RANK_CONSTANT` defaults to **30** — grep the symbol in `core/config.py`; a line
  number cited here has already rotted once. A mismatch against the live **search** pipeline
  triggers automatic recreation on startup (`ensure_search_pipeline_exists`). Since #401 the
  **ingest** pipeline self-heals the same way: `_check_existing_pipeline_config` compares
  `model_id`, `field_map` and `batch_size` against `_build_neural_ingest_pipeline`, so
  repointing what gets embedded reaches upgraded deployments and not only fresh installs.
  It also compares the processor list's **shape** — exactly one processor, and it a
  `text_embedding`. It used to iterate to the first `text_embedding` and return on it, so
  an **extra** processor (a stray `set`, a second embedding, anything left by a manual PUT
  or an older release) and a **reordering** were both invisible and survived every boot.
  A processor ahead of the embedding can rewrite the very field being embedded, and the
  check reported a perfect match.
  `batch_size` is compared only when the live pipeline has one (the creation path drops it on
  OpenSearch versions that reject it, and treating that as drift is a boot loop), and a
  `field_map` change still needs a **reindex** before existing documents embed the new field.
- **A field rewrite acts on `version_conflicts`**: `reindex_dispatch.requeue_after_version_conflicts`.
- **Every delete AND every targeted rewrite of the chunks index goes through
  `chunk_plane_query`** (issues #400, #405).
  Re-indexing overwrites `{file_uuid}_{chunk_index}` in place, so a shorter re-chunk used to
  orphan the tail — stale text, stale speakers, stale timestamps, still returned by search and
  by RAG chat. `index_transcript_chunks` prunes `chunk_index >= len(chunks)` after the bulk
  load, so the first index after transcription still pays no `delete_by_query`.
  Since v6 the index also holds digest documents, so the predicate is one of **three** —
  see "Index v6" below; picking the wrong one either strands a digest or destroys it.
  `extra_filters=` lets a caller narrow *within* the chunk plane without forking the
  predicate — `app/tasks/search/rename_propagation_task.py` uses it.
- **The prune's gate is an `mget`, and it must never go back to being a `count`** (issue
  #435). A `count` is a **search**, and a search sees only what the last refresh made
  visible; the bulk load above uses `refresh=False`. So a second index of one file inside
  the refresh window used to find an empty tail, skip the delete, and orphan the chunks
  **permanently** — nothing later re-examined them. Measured before the fix: a back-to-back
  pair of `index_transcript_chunks` calls completes in 125–224 ms and **the tail survived 11
  of 12 pairs**, and *nothing serialises the callers* — five dispatch sites reach the
  single-file task, including `api/endpoints/files/reprocess.py` (user-triggered, no
  in-flight check) and the recovery sweep, which branches on the index record being
  **missing** rather than on the original task having stopped. `mget` addresses documents by
  id, reads the translog and is realtime, so it sees the tail the instant it is written; it
  also works on a pre-v6 corpus by construction. Both `_prune_stale_chunks` and
  `_prune_stale_digests` use it.
  - The probe is a **window** of `_ORPHAN_PROBE_WINDOW` (64) ids, not one id: a partially
    failed bulk load can leave a hole, and `test_a_shorter_resection_leaves_no_orphan_digest`
    plants its orphan at `sections + 3`.
  - **A `_seq_no`/`_version` predicate cannot replace it.** `delete_by_query` runs as a
    scroll **search**, so it has the same visibility dependency — measured, a
    `delete_by_query` over 4 unrefreshed documents deletes **0**. That is also why the prune
    `indices.refresh()` *after* the gate fires and before the delete.
  - **Refreshing before the gate instead would cost 23–44% of every full reindex**: measured
    at ~95 ms median per file (near-flat in index size — it is dominated by building the HNSW
    graph for the vectors just written), i.e. +41–79 s on a 432-file run that takes 182 s.
    The `mget` costs 4.0–4.8 ms against the 3.7–4.1 ms count it replaced.
  - Still **not** guaranteed: two genuinely overlapping index calls for one file are not
    serialised by anything. A probe cannot find a tail a concurrent writer has not written
    yet. That is a coordination problem, not a visibility one.
- **Chunk docs snapshot `speaker` / `speakers` / `title`; renames must be propagated**
  (issue #405). Chat's speaker axis resolves the display name from **Postgres** and filters the
  index with an exact `terms` match on `speaker` (`filters._build_filters`), so an
  un-propagated rename makes every pre-rename chunk unreachable under the only name the user can
  ask about — and the model answers from the remainder. `app/tasks/search/rename_propagation_task.py`
  owns both rewrites (`propagate_speaker_rename` / `propagate_title_rename`, cpu queue) and
  every rename path dispatches through its `dispatch_speaker_rename`, which coalesces per file.
  Both bump the chat corpus version, or chat keeps serving the pre-rename retrieval for the
  cache TTL. Once #383's digest tier lands, rename joins the digest-regeneration triggers
  (addendum G1) — the seam is that module's `_finish`.
