# RAG answer-quality: measurement tracking

Internal: versioned in the repo but not published (Docusaurus builds from `docs-site/docs/` only).
Settled results that are safe to state publicly belong in
`docs-site/docs/developer-guide/rag-evaluation.md`. No dataset prose here: question and reference
text stays out of git; metrics, config names and conclusions only.

Setup: chat over AMI and ELITR transcripts, `gemma-4-e4b` on a local vLLM, 81 questions on AMI (25
single-file specific, 25 single-file general, 25 multi-file, 6 negative controls), one variable at a
time. AMI recall is a lexical floor: it ranks arms but understates absolute quality.

## First campaign (2026-08-21, pre-ELITR injection)

| ctx / pool / final_chunks / per_file / rerank | chunks | AMI recall | content cov | neg-ctrl | latency |
|---|---|---|---|---|---|
| Shipped default 8k / 48 / 12 / 4 / on | 17.3 | 5.6% | 20.3% | 6/6 | 47.5 s |
| 60k / 48 / 40 / 12 / on | 39.3 | 9.3% | 26.7% | 6/6 | 55.0 s |
| 60k / 128 / 40 / 12 / on | 42.5 | 6.5% | 23.3% | 6/6 | 54.1 s |
| 60k / 48 / 40 / 12 / off | 39.3 | 11.5% | 29.3% | 6/6 | 53.9 s |

## Second campaign (2026-08-21, post-injection corpus of 2,268 files)

Judge calibrated first (Cohen's Kappa 0.857). Numbers are not comparable with the first campaign:
the injection shifted index-wide statistics.

| arm | config | AMI recall (all) | multi_file | judge content-bearing | neg | median latency |
|---|---|---|---|---|---|---|
| shipped | 8k / 48 / 12 / 4 / rerank on | 3.9% | 4.1% | 54/81 (multi 14/25) | 6/6 | 49.3 s |
| budget, rerank on | 60k / 48 / 40 / 12 / on | 6.9% | 7.4% | 58/81 (multi 16/25) | 6/6 | 55.9 s |
| budget, rerank off | 60k / 48 / 40 / 12 / off | 6.5% | 6.8% | 60/81 (multi 18/25) | 6/6 | 56.0 s |

Outcome: the budget gain reproduces (about 1.8 times); the reranker-off gain does not. Shipped:
`final_chunks` 40 and `max_chunks_per_file` 12; rerank on and `candidate_pool` 48 unchanged.

## ELITR-277 (second corpus): token-F1 floor, medians

| arm | who | what | when | howmany | all median | all mean |
|---|---|---|---|---|---|---|
| shipped 8k / 48 / 12 / 4 | 0.057 | 0.115 | 0.118 | 0.078 | 0.087 | 0.124 |
| budget 60k / 48 / 40 / 12 | 0.053 | 0.113 | 0.105 | 0.106 | 0.087 | 0.121 |

A wash on single-meeting factoid QA: the no-harm half of the check.
