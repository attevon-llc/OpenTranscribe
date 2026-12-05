# search — relevance arms (#1076 SQ-R)

Read before changing a field boost, a score term or a fusion default on the Search page. Plan:
`docs/design/v080_search_phase2_plan.md` section 8.2.

Every arm is an **env-only measurement knob** (`core/settings_search.py`, #566) that defaults to
the production behaviour. A winner flips a default in a later commit after a measured both-corpus
win; nothing here changes ranking until then. `tests/unit/test_plain_query_body_unchanged.py`
(the SQ-Q byte-identical fixture) runs with every knob at its default.

| knob | default | what it changes | code |
|---|---|---|---|
| `SEARCH_BOOST_TITLE` | `2` | weight of `title` in the BM25 leg's field list | `relevance_arms.field_boosts` via `_get_search_fields(boosts=)` |
| `SEARCH_BOOST_SPEAKER` | `3` | weight of `speaker` (still dropped under a speaker filter) | same |
| `SEARCH_SUMMARY_RRF_WEIGHT` | `0` (off) | adds `weight / (k + rank)` to a file's score, `rank` = its place in the summary plane's own ranking (top 100), `k` = `SEARCH_RRF_RANK_CONSTANT`. Reorders files the chunk plane returned; never adds a file | `file_rerank` |
| `SEARCH_FILE_SCORE_BETA` | `0` (off) | adds `beta * ln(1 + matching chunks)` to a file's score (`total_occurrences`) | `file_rerank` |
| `SEARCH_RECENCY_ENABLED` | `false` | wraps the BM25 text clause in a `function_score` with a `gauss` decay on `upload_time` | `relevance_arms.recency_decayed` |
| `SEARCH_RECENCY_SCALE_DAYS` / `SEARCH_RECENCY_DECAY` | `180` / `0.5` | the decay's `scale` and `decay` | same |

Rules these rely on:

- **Field boosts are the Search page's only.** Chat retrieval shares `_get_search_fields` and
  keeps the historical weights (`boosts=None`): its own A/B (#363) measured another surface.
  `1.0` prints `^1`, `2.5` prints `^2.5`, never `^2.0`, or the byte-identical body breaks.
- **File-level terms are in RRF units and apply to a fused response only** (`is_fused_rrf`). One
  rank-1 hit on one leg is `1 / (k + 1)` = 0.032 at k=30; neighbouring ranks differ by about
  0.001, so a `beta` of 0.001 to 0.01 is the useful range. They run before the BM25 backfill sets
  its floor from the result, and refresh `relevance_percent`.
- **The summary plane is read through `search_summary_plane`**, which resolves the caller's
  tenant space itself and gets the search's own filters, so the two lists cover the same files.
  It costs one extra request, only while the knob is on and the sort is relevance.
- **Recency sits inside the leg's `bool.must`**, not around the leg: `hybrid_text_leg`, the split
  keyword execution and the page highlight pass read that structure. A browse (`match_all`) is
  never decayed. Chunks of one file share `upload_time`, so within-file order does not move.
  Decay docs: https://docs.opensearch.org/latest/query-dsl/compound/function-score/ (`origin`
  defaults to `now` on a date field; `scale` needs a unit; `decay` is the score at `scale`).
  The hybrid query itself must stay top-level (hybrid docs); `function_score` goes inside a
  sub-query, never around the hybrid query.
- **Not an arm here: OpenSearch Search Relevance Workbench.** It needs Dashboards and its metric
  implementation is not `trec_eval`; the tie-break trap in `rag-evaluation.md` makes metric
  identity part of the claim.

## Running an arm (`--surface search`)

One bench flag per knob; the run records every knob and the fusion pipeline slug under
`metrics.json` -> `index.relevance_arm`, so an arm and its control differ by a visible value.
The flags set the settings object in the benchmark process (which imports the same service the
app runs), so no env change and no restart. They are refused on the chat surface.

| arm | flags |
|---|---|
| control | none (`--control-name p2-control`) |
| 1 title | `--boost-title 4`, `--boost-title 6` |
| 1 speaker | `--boost-speaker 1` |
| 1 summary source | `--summary-rrf-weight 1`, `--summary-rrf-weight 0.5` |
| 2 recency | `--recency` (gate on the synthetic tier with planted recency intent) |
| 3 file score | `--file-score-beta 0.001`, `--file-score-beta 0.003`, `--file-score-beta 0.01` |
| 4 fusion at file level | `--fusion rrf --rank-constant 60`; `--fusion normalization --normalization-technique z_score --combination-technique arithmetic_mean`; `--fusion normalization --normalization-technique min_max --combination-technique arithmetic_mean --combination-weights 0.7,0.3` |

Compare an arm with the control, per mode, with a paired bootstrap per corpus and class:
`python3 scripts/benchmark_rag.py --compare-only <control dir> <arm dir>` (needs no stack). Run
the arms one after another on one stack, never in parallel.
