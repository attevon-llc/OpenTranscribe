# search — speed, limits and paging (#1076 SQ-P)

Read before changing the result-list total, the over-fetch cap, the fused window or a speed
knob. Plan: `docs/design/v080_search_phase2_plan.md` section 9.

## Limits

| limit | mechanism | rule |
|---|---|---|
| files total | `search_totals.py` | Page-independent. Keyword: the BM25 body's `total_files` cardinality. Hybrid: that count plus the fused window's files the BM25 query does not match (a `window_files` filter agg on the backfill's own request, no extra round trip), flagged `total_files_estimated` ("about N files": kNN has no total). Never `len(window)`: the window grows with the page. `tests/unit/test_search_total_stable_across_pages.py` |
| files a list can page through | `SEARCH_MAX_OVERFETCH` (100..10000, default 1000) | `total_pages` covers `min(total, cap)`; past the cap the response sets `results_capped` and `reachable_files`, and the page says "Showing the top N files". The coordinator's measurement (p95 at 1,000 / 2,000 / 5,000) sets the value |
| fused hybrid window | `SEARCH_HYBRID_PAGINATION_DEPTH` (0 = page-1 over-fetch, 10 x page size) | Sent as the hybrid query's `pagination_depth`, and `size` equals it. Never a function of the page (#1079) |
| snippets per card | `SEARCH_MAX_SNIPPETS_PER_FILE` (10) | Kept; "Show all M matches" pages the rest with a cursor (below) |

`cardinality` is exact up to 10,000 distinct files (`precision_threshold`), approximate above;
a total above that is flagged as an estimate too.

The starved neural-only body (no BM25 match, #606) is sized as for page 1 as well: its groups are
the whole list, so a growing window would make the total grow.

Docs: https://docs.opensearch.org/latest/vector-search/ai-search/hybrid-search/pagination/ ;
https://docs.opensearch.org/latest/vector-search/ai-search/hybrid-search/collapse/ ;
https://docs.opensearch.org/latest/aggregations/metric/cardinality/

## Speed arms (plan 9.2)

Env-only measurement knobs (#566); each default is the behaviour before it. The coordinator
measures them on a stack; a winner flips a default in a later wave.

| knob | default | what it changes | code |
|---|---|---|---|
| `SEARCH_REQUEST_CACHE` | `true` | `request_cache` on the size-0 facet and match-count requests. True is the index default for size 0, so the count request is unchanged; false bypasses the cache | `facets.get_facets`, `HybridSearchService.count_matches` |
| `SEARCH_EAGER_GLOBAL_ORDINALS` | unset | `eager_global_ordinals` on `language` and `content_type` (updatable in place, the field's other parameters kept) | `index_tuning.py`, at bootstrap per live index |
| `SEARCH_HYBRID_DISTINCT_GROUPS` | unset | `index.neural_search.hybrid_collapse_distinct_groups_enabled` (3.10): the fused window holds up to `size` distinct files instead of `size` chunks deduplicated | `index_tuning.py` |
| `SEARCH_HYBRID_BM25_EXACT_ONLY` | `false` | the hybrid BM25 leg (and its highlighter) on `content.exact` only, the keyword body's field | `collapse_bodies._build_collapsed_search_body` |
| `SEARCH_PROFILE` | `false` | `profile: true` on the collapsed search; logs shard query/fetch time beside `took` and the wall time | `search_profile.py` |
| (metric) | always on | `search_query_vector_cache_total{result}`: hit rate of the per-process query-vector cache, the pagination arm | `semantic_clause._cached_vector` |

Rules:

- **Unset index knobs read nothing.** `apply_index_tuning` touches an index only when a knob is
  `true` or `false`, and writes only when the index differs; a cluster that refuses a setting
  logs a warning and keeps searching. Index knobs are applied by the backend's bootstrap, so
  set them in `.env` and restart the backend; the bench flags cover the query-side knobs only.
- **Distinct groups is read on every request**, so changing it between two pages of one list
  makes the pages inconsistent (OpenSearch's collapse docs): bootstrap only, never per request.
- **The profile is not the request time** (#1064): it leaves out network, queueing and the
  collapse `inner_hits` expand phase. The log line always carries the wall time; time arms end
  to end (`--latency N`), never by `took` or the profile.

Docs: https://docs.opensearch.org/latest/search-plugins/caching/request-cache/ ;
https://docs.opensearch.org/latest/mappings/mapping-parameters/eager_global_ordinals/ ;
https://docs.opensearch.org/latest/api-reference/search-apis/profile/

## Paging and the cursor rule (plan 9.4)

- **The search page pages inside a bounded in-memory window** (client-side cut, #1078). That is
  not database `OFFSET`, and it stays: `SEARCH_MAX_OVERFETCH` bounds it and the page states the
  cap.
- **The in-file "show all" list and any new list endpoint use an opaque cursor**
  (`infile_paging.py`, `GET /search/occurrences`): a point in time on the tenant's read alias
  (`keep_alive=1m`, `allow_partial_pit_creation=false`), `search_after` on
  `(start_time, chunk_index)`, one extra hit fetched so the last page is known and its PIT closed
  when it is served. `test_chunks_index_read_write_discipline.py` treats `create_pit` as a read.
- **The cursor** (`search_cursor.py`) is `base64url(version byte | JSON | HMAC-SHA256[:16])`, the
  key derived from `JWT_SECRET_KEY` with a fixed label, bound to (user, tenant, file, query). Any
  edit, another version, another key or another request is `InvalidCursorError` (400
  `invalid_cursor`); an expired PIT is `CursorExpiredError` (410 `cursor_expired`, the client
  restarts the list). A cursor never widens scope: every page re-applies the caller's filters.
- **Open PITs are bounded by the cluster** (`search.max_open_pit_context`, 300 per node): at one
  minute each that caps concurrently paging lists; the route is rate-limited like `/search`.
- A new list endpoint reuses `search_cursor` with its own binding; never a `from` offset.

## Measuring (coordinator, on a fresh stack; never in a lane)

The query-side knobs have `--surface search` flags (`scripts/rag_bench/relevance_arms.py`):
`--max-overfetch N`, `--pagination-depth N`, `--[no-]request-cache`, `--[no-]bm25-exact-only`,
`--[no-]search-profile`. Each run records every knob under `metrics.json` ->
`index.relevance_arm`. The index-level knobs are `.env` settings applied at backend startup.

- **The cap (9.1, Q12):** on the 10k-file scale corpus (`python3 -m tests.eval.synthetic
  generate --scale`, injected on the fresh stack), run `--latency 200 --slo
  backend/tests/eval/slo/search.json` once per `--max-overfetch 1000|2000|5000`, and set
  `SEARCH_MAX_OVERFETCH` to the largest value whose hybrid page-1/page-5 and keyword page-1 p95
  stay within the SLO.
- **The window (9.1):** `--pagination-depth 0` (control) against `400`, `1000`, and the same with
  `SEARCH_HYBRID_DISTINCT_GROUPS=true`; gate on R@50 of the semantic-only gold and on p95.
- **Speed arms (9.2):** one run per arm against the control, compared with `--compare-only`;
  the query-vector cache hit rate is `search_query_vector_cache_total` over a paged run.
