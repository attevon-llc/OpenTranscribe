---
---

# RAG Evaluation Methodology

How OpenTranscribe's retrieval and chat quality is measured, what the numbers mean, and how to
reproduce them. [RAG Chat (Internals)](./rag-chat.md) documents how retrieval *works*; this page
documents how we know whether it works **well**, and the ways a retrieval benchmark can quietly
lie to you.

The long-form record (stage-by-stage results, bake-off arms, the corpus-agreement study, judge
calibration and live-probe notes) is kept in the repository:
[`docs/results/rag/rag-evaluation-record.md`](https://github.com/attevon-llc/OpenTranscribe/blob/master/docs/results/rag/rag-evaluation-record.md).
This page is the method; that file is the evidence.

## Why this page exists

A retrieval number is easy to produce and easy to get wrong. Every measurement is reported with the
corpus it ran against, the metric implementation that computed it, and the control it is compared
to. Where a result is not defensible, it is labelled as such rather than rounded up.

1. **A metric with no named implementation is not a result.** Different libraries disagree on nDCG
   for identical input; see [Metric implementation](#metric-implementation-matters).
2. **Every retrieval-affecting change reports its delta against the previous stage as control**, per
   query class and per model tier. A win in one tier and a loss in another is not a win, and the
   lookup class must never regress.
3. **Negative results are recorded**, including configurations we tried and rejected.

## What gets measured

Four query classes, because they fail differently:

| Class | Example | What it stresses |
|---|---|---|
| **lookup** | "what did Dana say about pricing?" | precision on a single passage |
| **multi-file** | "what did we decide about pricing across all my recordings?" | evidence assembly across N files |
| **summarize** | "summarise the Q3 planning meetings" | coverage: did every relevant file contribute? |
| **aggregation** | "how many meetings mentioned the vendor contract?" | exactness; answered via search aggregations or SQL, never by an LLM counting |

The harness drives the **chat** retrieval path (`retrieve_chunks`), not `/api/search`, because chat
fuses over a different window than the search UI. Two stages (`retrieve`, and `rerank` with the
production cross-encoder) and two scopes (`corpus`, as chat does; and `gold-files`, an oracle upper
bound) are measurable, which separates "the right meeting never surfaced" from "the right meeting
surfaced and the wrong passage won". No LLM is involved at any point, so a deployment with no
LLM provider stays measurable.

## Evaluation corpora

OpenTranscribe is an open-source research product, so non-commercially licensed corpora are usable
for development, tuning and internal validation. The restriction is on **publication**.

| Tier | Licences | Use |
|---|---|---|
| **A, publishable** | MIT, Apache-2.0, CC-BY, CC0, public domain | may appear in published results |
| **B, internal only** | NC, CC-BY-NC(-SA), research-use-only, restrictive EULA | full internal use; never a published number |
| **C, unobtainable** | paywalled, requires a signed agreement | recorded and skipped |

The tier travels with the data into the results files, so publishable and internal-only tables are
separated mechanically.

:::warning[Platform metadata is not a licence]
Repository and dataset-hub metadata has misrepresented the real terms repeatedly (a mirror serving
an older, non-commercial release; a hub field saying CC-BY while the archive's own `LICENSE.txt`
says CC BY-NC-ND; a blank licence field on a research-only dataset). Always trace the licence to the
original corpus's own terms.
:::

Three kinds of corpus are used:

- **Committed fixtures**: small, fast, deterministic; run on every change.
- **Public benchmark corpora**, acquired reproducibly by `scripts/bench/fetch-rag-eval-data.sh`, which
  records source URL, licence, tier and SHA256 per artefact and supports offline `--verify`. QMSum
  (MIT, 1,576 human queries with gold spans) is the backbone of published retrieval numbers; MIRACL,
  CIRAL and Mr. TyDi cover multilingual retrieval; AMI, ICSI and Earnings-21 contribute real
  timings and speaker structure but have no relevance judgements, so they cannot score retrieval.
- **Synthetic** (`backend/tests/eval/synthetic/`): deterministic from a seed, no LLM, gold sets known
  by construction and re-derived by a validator before use. It exists because **multi-file** and
  **aggregation** have no public corpus with ground truth. Its risk is realism, not correctness, so
  the generator reports the BM25 R@1 and near-duplicate rate of its own output.

## Metric implementation matters

We use [`pytrec_eval_terrier`](https://github.com/terrierteam/pytrec_eval), a maintained fork that
publishes wheels, wrapping NIST's `trec_eval` C implementation. This is not a convenience choice:

| Case | pytrec_eval | ranx | sklearn |
|---|---|---|---|
| graded 3/2/1, nDCG@10 | 0.922495 | 0.922495 | 0.922495 |
| tie, gold sorts first | **0.630930** | **1.000000** | 0.5 |
| tie, gold sorts last | **1.000000** | **0.630930** | 0.5 |

That is a 0.369 absolute nDCG@10 divergence on the same input: `trec_eval` breaks ties by document
id descending, `ranx` by dictionary insertion order. Three more behaviours the harness handles
explicitly: `ndcg_cut_10` truncates the ideal DCG at *k* while bare `ndcg` does not; unjudged
documents score zero but still consume a rank slot; and **a query present in the qrels that the run
did not answer is silently omitted**, so `mean(results.values())` flatters exactly the regressions
worth catching.

:::danger[Tie-breaking can manufacture a result]
Chunk documents are identified `{file_uuid}_{chunk_index}` and digests `{file_uuid}_digest`. In ASCII
`d` sorts above every digit, so at identical relevance scores a digest ranked 1st of 13. A stage
that introduces digest documents could pass an nDCG gate on document naming alone. The harness
re-sorts by `(-score, doc_type, file_uuid, chunk_index)` before scoring, and a test swaps id
conventions and asserts the metric is unchanged.
:::

`trec_eval` is an **evaluation-only dependency**, isolated in `requirements-eval.txt` and never built
into published images: several of its source files carry a research, non-commercial permission.

## Paired significance

`tests/eval/harness/significance.py` turns two runs' per-query results into a per-`(corpus,
query_class, measure)` verdict on whether their difference is distinguishable from noise.
`scripts/bench/benchmark_rag.py --compare-only <baseline-A> <baseline-B>` reads two committed baseline
directories and needs no running stack.

The primary method is a seeded paired bootstrap (10,000 resamples over the *paired* per-query
deltas, fixed seed, so a quoted 95% interval is bit-for-bit reproducible). The secondary method is
a paired t-test on the same deltas, reported alongside the interval rather than instead of it. A
confidence interval containing 0 means the sample cannot distinguish the delta from no change *at
this query count*, not that there is no effect.

## Reproducing the numbers

```bash
# 1. an isolated stack, never the shared dev one
./opentr.sh start dev --fresh rag403 --port-offset 100

# 2. the corpora (once), then inject + index through the PRODUCTION indexer
./scripts/bench/fetch-rag-eval-data.sh --accept-licenses
./scripts/bench/inject-eval-corpus.sh --fresh rag403 --corpus qmsum

# 3. measure
./opentr.sh bench rag --fresh rag403
```

`bench rag` needs no GPU, no ASR and no LLM. Results land in
`backend/tests/eval/baselines/<control-name>/`: `metrics.json` and `metrics.md` (byte-identical
across runs), `answers.md`, and `runinfo.json` (elapsed time, deliberately outside the claim).
Compare a later stage against a committed control with
`--compare backend/tests/eval/baselines/stage1-baseline/metrics.json`, which prints the per-class
delta table.

A result is reproducible only when five things are pinned, and all are recorded with it: the
**corpus** (dataset versions and checksums), the **corpus state** (the injection manifest), the
**seeds**, the **metric implementation and version**, and the **embedding model** (in
`metrics.json`'s `index` block, because it is part of the claim). A retrieval number that does not
name its embedding model is not comparable.

## What we cannot currently claim

A benchmark's limits are part of its result:

- **Publishable retrieval quality rests on QMSum.** The other publishable corpora supply realism,
  multilingual coverage or long-context, not additional English meeting-retrieval judgements.
- **`multi_file` and `aggregation` have no real-data ground truth anywhere**, so both rest on the
  synthetic tier.
- **Injecting synthetic data moves the QMSum numbers**, because both corpora share one index and its
  document frequencies. Run the QMSum-only control before and after, and never compare a
  measurement taken across the injection.
- **No *generation* quality number is a headline claim.** Aggregation exactness is scored;
  faithfulness, citation correctness and answer prose are measured only by the answer-quality
  harness described in the record, and the synthetic tier is not a source of generation ground
  truth.
- **Multilingual coverage is 20 languages scored, not 100.** The unscored remainder has a specific
  reason each (no public benchmark with judgements, transcripts but no queries, or
  non-commercial licensing).

## Related

- [RAG Design Decisions](./rag-design-and-validation.md): why retrieval is shaped this way
- [RAG Chat (Internals)](./rag-chat.md): the pipeline as it exists today
- [The full record](https://github.com/attevon-llc/OpenTranscribe/blob/master/docs/results/rag/rag-evaluation-record.md)
