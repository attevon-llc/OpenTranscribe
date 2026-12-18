# Chat: the router, structured blocks, counted tier and overview

`router.py` classifies a turn into `lookup` / `summarize` / `aggregate` / `temporal` from a
lexicon plus structural signals. It loads no model and makes no call; the only LLM signal is an
optional `INTENT:` line on a rewrite that was **already being paid for**, so turn 1 still makes
zero calls before retrieval. Two invariants bound the cost of a misroute:

1. **The chunk tier is never removed** — a misrouted query retrieves the same evidence it would
   have, and `[n]` markers still resolve.
2. **Structure only ever REMOVES a non-chunk tier; it never changes the label.** A signal that
   could *promote* would let corpus size alone reroute an ordinary lookup, which is the one
   regression D5 forbids. Measured lookup leakage: **0.104%** (2 of 1,923 labelled queries).

Several blocks can precede the excerpts, in a fixed order, and **all of them come off the top of
the excerpt budget** rather than out of what is left after it:

| Block | Built by | Why it outranks excerpts |
|---|---|---|
| `<counted>` | `aggregation_service.answer_aggregation` | It *is* the answer to "how many"; excerpts are examples beside it |
| `<overview>` | `mapreduce.build_overview` | It covers every recording in scope; excerpts cover a handful |
| `<recurrence>` | `recurrence.detect_recurring_items` | Items that recurred across TWO OR MORE recordings; excerpts show only one at a time |
| `<synthesis>` | `fanout._maybe_run_enrichment` → `prompt_blocks.format_synthesis_block` | A machine-drafted reconciliation of evidence, not itself evidence |

Base rules exist for each, because rule 3 ("answer from the excerpts") fights all of them: rule
**10** says report a `<counted>` number exactly and never recount from the excerpts; rule **12**
says cover every recording an `<overview>` lists rather than narrowing to whichever have
excerpts (rule **14** is the same block's focus-speaker variant); rule **13** says a
`<recurrence>` item is "recurred", never "open"/"done" (this data carries no completion status);
rule **15** says treat a `<synthesis>` block as an unverified draft, not a source. Rule **11** is
unrelated to any block — it is the same-language-as-the-question rule. `prompting.py`'s
`_RULE_*` module constants are the index; don't infer a rule's subject from its number without
checking there.

### The counted tier never lets a model count

"How many meetings discussed X" is not a retrieval question. Ranking twelve chunks and asking a
model to count them yields a confident number that is wrong whenever the answer exceeds the
excerpt budget — on a corpus, usually. So the tier counts with OpenSearch aggregations and
Postgres and hands over a table. Three constraints are not negotiable:

- **No `search_pipeline` and no `hybrid` clause on an aggregation body.** OpenSearch 3.4 throws
  `ArrayIndexOutOfBoundsException` inside `score-ranker-processor` when an aggregation meets
  hybrid + collapse + RRF. This is a crash, not a style rule.
- **A truncated bucket list is refused, never reported.** An aggregation that dropped a shard's
  tail is a wrong answer that looks like a right one.
- **The DATE filter is resolved in Postgres, not on the index** (#403 R7). `_temporal_bounds`
  is the pure half; `_files_in_period` intersects `media_file.recorded_date` into the scope's
  uuid list and the OpenSearch body never sees a date at all. Two reasons, both correctness:
  the index lags a user's correction by a whole reindex — and a user-correctable date is the
  point of `recorded_date_locked`, so an index-side filter would make the correction silently
  not apply — and scope resolves relationally everywhere else in this package for exactly the
  same reason. Past `CHAT_MAX_SCOPE_FILES` it **declines** rather than truncating.
  ⚠️ It filters `recorded_date`, which means it **excludes every file that has none**, so
  `coverage["undated_files_excluded"]` is not optional decoration: on a library the resolver
  has not swept, the count is a floor and the user has to be told. And `coverage["date_sources"]`
  reports WHICH source dated each counted file — "3 meetings in March, dates from filenames"
  is checkable; a bare 3 is not.
  This replaced a `range` on the index field named `upload_time`, which was fed
  `(creation_date or upload_time)` — so the field lied about what it held, and on the eval
  corpus it held one distinct value across all 432 files. `_occurrence_count` never received
  the clause at all while `coverage` reported the filter applied; because base rule 10 tells
  the model to report a counted block **exactly**, that over-claim became a confident wrong
  sentence in the answer rather than a stray dict key.
- **Occurrences are counted over segments, not chunks.** Chunking overlaps a long turn's tail into
  the next chunk, so counting occurrences over chunk documents double-counts every overlap. File
  *coverage* is fine over chunks — a file is counted once either way.

Every shape **declines** rather than guessing: a number from the wrong mechanism is
indistinguishable from a number from the right one, so falling back to ranked excerpts is strictly
better than a confident wrong count.

### The overview: ranking is not mapping

`mapreduce/` (a package, not a single module — see its `__init__.py`) is `tree_summarize` over
the digest plane. Level 1 of the map already ran at
ingest — the extractive digest **is** the per-file map output — so a summary over 1,000 recordings
costs zero map-time work.

⚠️ **For a bounded scope the map reads `file_facts` for every file in it (`scope_digest_hits`) and
ignores relevance.** It does *not* use the ranked digest leg, and that will look like a redundant
second path until you know why: asked for 50 sections over a 25-file scope, `retrieve_digests`
returned 50 sections drawn from **8 files**, because sections cluster by relevance — that is what a
ranker is for. The composed block was headed `recordings: 8` and the model answered *"8 vendor
review board sessions"* over a scope of 25. **Ranking picks the best passages; mapping covers every
document.** Raising `size` does not fix it: ranking gives no coverage guarantee at any K.

The ranked leg survives only for the unbounded "all accessible" scope, where mapping over
everything is impossible — and there the header reports what it covered (`8 of 25 in scope`)
rather than presenting the covered count as the total.
