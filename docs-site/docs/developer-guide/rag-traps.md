---
title: "RAG traps and the guard for each"
description: "RAG traps and the guard for each"
---

Part of [RAG — Design Decisions and How We Validated Them](./rag-design-and-validation.md).

## The traps

This is the section that should earn or lose your trust in the numbers, because every one of
these was found *after* it had already produced a plausible result.

### 1. A corpus can decide your retrieval score before your retriever does

Measuring BM25 over all 1,576 QMSum queries with one identical qrels convention, and varying only
which domain the meetings come from:

| Domain | R@1 | Median rank of gold | Other meetings scoring ≥90% of gold |
|---|---|---|---|
| Product (AMI — one fictional scenario, 137 meetings) | **0.124** | 22 | **49.2** of 136 |
| Academic (ICSI) | 0.234 | 4 | 22.1 |
| Committee (parliamentary) | **0.664** | 1 | 2.2 |

Same retriever, same metric, **5.4× difference**. The AMI "Product" meetings are all the same
fictional remote-control design scenario with the same four role names, and are really only 35
distinct projects recorded across multiple sessions. *"What did the Project Manager say about the
buttons?"* legitimately matches dozens of them; exactly one is marked relevant, so the retriever
is penalised for being right. This is **qrels false-negativity**, a property of the corpus, not a
retrieval defect.

The composition effect is bigger than the scale effect:

- Deduplicating to one session per AMI series (130 documents) lifts R@1 from **0.289 to 0.422**.
- Adding 569 cross-domain distractors — a **5.4× larger index** — costs 6 points (0.422 → 0.361).
- Adding back 107 near-duplicate AMI sessions costs **13 points** (0.422 → 0.289) *while shrinking
  the index*.

**Near-duplicate structure costs more than scale.** Any benchmark that pools all 232 meetings is
substantially measuring its own corpus construction. The practical rule adopted: always report
per-domain alongside pooled, and never present the naive pool as a headline without labelling it.

### 2. A document-naming convention can manufacture a gate pass

Transcript chunks are identified `{file_uuid}_{chunk_index}`; digests are
`{file_uuid}_digest`. `trec_eval` breaks tied scores by **document id, descending**, and in ASCII
`d` sorts above every digit.

Measured, at *identical* relevance scores:

```text
gold = '3f2a9c10_digest'  →  rank  1 of 13
gold = '3f2a9c10_11'      →  rank 10 of 13
gold = '3f2a9c10_0'       →  rank 13 of 13
```

Ties are not incidental here. RRF scores are sums of `1/(k + rank)` over integer ranks, so
identical ranks in different legs produce bit-identical scores **structurally**.

Now line that up with the plan: Stage 3's gate is *"nDCG@10 improves on the multi-file class"*,
and Stage 3 is the stage that introduces digest documents. **It could have passed its own gate on
document naming alone, with no retrieval improvement whatsoever** — and the result would have
looked exactly like a win.

The harness re-sorts every run by `(-score, doc_type, file_uuid, chunk_index)` and re-emits
strictly decreasing synthetic scores, so the evaluator's id tie-break can never reach a result.
Two tests pin it: one swaps the id conventions and asserts the metric is unchanged, and a second
asserts that raw `trec_eval` *would* have scored them differently — the guard test that proves the
hazard is real rather than theoretical.

### 3. Two metric libraries, identical input, 0.369 apart

| Case | pytrec_eval | ranx | sklearn |
|---|---|---|---|
| graded 3/2/1, nDCG@10 | 0.922495 | 0.922495 | 0.922495 |
| tie, gold sorts first | **0.630930** | **1.000000** | 0.5 |
| tie, gold sorts last | **1.000000** | **0.630930** | 0.5 |

**0.369 absolute nDCG@10 on the same input**, caused entirely by tie-breaking policy:
`trec_eval` by docid descending, `ranx` by dictionary insertion order, `sklearn` by averaging the
tied gains. On the non-tied case all three agree to six decimal places, which is exactly why this
is easy to miss — you validate on a clean case and never see it.

The conclusion is stated as a principle on the methodology page: **a metric with no named
implementation is not a result.** The engine, its version, and the relevance policy are written
into every results file.

### 4. The library omits the queries you most need to see

`pytrec_eval` silently drops any query present in the qrels that the run did not answer. So
`mean(results.values())` averages over the queries you *answered* — and **flatters exactly the
regressions worth catching**. A change that breaks retrieval for 200 queries and returns nothing
for them scores *nothing* for them, not zero, and the mean can go **up**.

The harness iterates the qrels query set rather than the results dict, substitutes 0.0, records
the unanswered set, and then asserts the denominator equals the number of qrels queries. Two
tests pin it, including one that computes the naive mean (1.0) beside the corrected one (0.5) on
the same input.

Three lines of code, and the highest-consequence three lines in the harness.

### 5. Platform licence metadata has been wrong four times

Not once, not as an anomaly. Four times in one project, in both directions:

| Dataset | Metadata said | Actual terms |
|---|---|---|
| AMI (OpenSLR mirror) | CC BY-NC-SA | The Edinburgh original v1.6.2 is **CC BY 4.0** |
| MeetingBank | Zenodo field `cc-by-4.0` | `LICENSE.txt` *inside the archive* says **CC BY-NC-ND 4.0** |
| `BeIR/*` | every repo tagged `cc-by-sa-4.0` | MS MARCO's own terms are **non-commercial research only** |
| OmniDocBench | HuggingFace `license` field **empty** — every automated check passes | prose "Copyright Statement": **research purposes only, not for commercial use** |

Each would have put an unpublishable number in a paper. The generalisable rule: **an absent or
permissive metadata field is not evidence of a permissive licence.** Read the card body, the repo
`LICENSE`, and any licence file shipped *inside* the archive — the last one binds.

**The MeetingBank case recurred, independently, during this page's own upkeep.** A fresh web
search run to survey corpora for a later research pass reported MeetingBank as "CC BY per
Zenodo" — reproducing, verbatim, the exact error the table above already caught by opening the
archive. Nothing new was learned about MeetingBank's licence; what this demonstrates is the
argument for maintaining this table at all: **a fresh external search result does not override a
measured finding already recorded here.** When the two disagree, re-verify from the primary
source — the archive, the repo's own `LICENSE`, the authors' site — never take the search result
as the tiebreaker.

The same trap has a tooling face: `pytrec_eval_terrier` declares MIT, but that covers the Python
wrapper; several embedded `trec_eval` C sources carry "permission is granted for use and
modification of this file for research, non-commercial purposes". Hence it is an **evaluation-only
dependency**, isolated in `requirements-eval.txt` and never built into a published image.

### 6. `ORDER BY start_time` is not a total order

The measurement was deterministic. The **index** was not.

Re-indexing one *unchanged* corpus three times:

| Run | Chunks | nDCG@10 (all) |
|---|---|---|
| initial | 119,950 | 0.1052 |
| after a stack rebuild | 119,949 | 0.1023 |
| after a forced re-index | 120,540 | 0.1029 |

Identical inputs each time — 232 files, 129,062 segments, 2,145 speakers — and the index was
internally coherent on every run. The chunking genuinely differed.

**Cause:** overlapping speech and interpolated backchannels routinely share an onset —
**3,072 tie groups covering 6,152 segments** in this corpus. Postgres returns tied rows in
physical storage order, which a delete-then-bulk-insert reshuffles:

```text
471.983  471.993  "Uh - huh ."
471.983  473.233  "I mean , if you did it at th..."
```

Whether that 10&nbsp;ms backchannel sorts before or after the 1.25&nbsp;s utterance it overlaps
decides whether the turn is split, which moves chunk boundaries, which moves the score.

The drift is about **2.8%** — the same size as a plausible real improvement. Stage 3 mandates a
full reindex, so its control and its treatment necessarily sit on different indexes; without this
fix that stage could have passed its gate on document reordering alone.

Every chronological segment read now orders by `(start_time, end_time, id)` — `id` last because
`start_time` *and* `end_time` can both tie. It is enforced by an AST detector over `backend/app`
rather than by 23 hand-edits and a hope, with an allowlist that requires a written reason.

This one was not only an evaluation problem: the same instability produced SRT/VTT cues in
different orders between exports, transcripts reordering between page loads, and the summariser
seeing a different transcript on each run.

:::danger[The rule this leaves behind]
**A control with an unmeasured reproducibility band is not a control.** Establish the band before
trusting any delta against it. Both of the traps that would have manufactured a Stage 3 pass —
document-id tie-breaking and index instability — were found by asking "what would make this gate
pass without the feature working?" rather than by a test failing.
:::
