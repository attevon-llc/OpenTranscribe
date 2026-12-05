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
