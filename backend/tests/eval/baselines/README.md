# Committed baselines — and which of them name their own embedding model

A retrieval number is a statement about a corpus **and** the model that vectorised it. Swap the
model and the same code over the same corpus produces a different number, so a baseline that does
not name its model cannot be compared to anything.

`metrics.json`'s `index` block carries that provenance, sourced from the **documents** rather than
from the settings table (issue #437: `search.embedding_model` and `search.opensearch_model_id` are
written by different endpoints with nothing reconciling them, so a settings-derived label can name
a model that never touched a vector):

| field | meaning |
|---|---|
| `embedding_models` | the models the indexed documents themselves report, sorted |
| `embedding_verdict` | `empty` / `unattributed` / `uniform` / `partially_unattributed` / `mixed` |
| `embedding_unattributed` | documents in the `"neural"` UNKNOWN bucket |
| `embedding_dimension` | the index's `knn_vector` dimension |
| `configured_embedding_model` | what the settings *say* — kept separately so drift is visible rather than collapsed |

The harness **refuses (exit 3)** to write a baseline over a proven-mixed vector space — two *named*
models — because cosine between two models is not a similarity, so the ranking being scored fused
two incomparable populations.

## Status of each baseline

Measured against the `otfresh-rag403` stack, index `_meta.version` 6, 210,908 documents.

| baseline | index when measured | provenance | status |
|---|---|---|---|
| `stage3-index-v6` | 210,908 | **recorded** | **re-derived** — reproduces bit-for-bit |
| `stage4-control` | 210,908 | **recorded** | **re-derived** — reproduces bit-for-bit |
| `stage4-routed` | 210,908 | **recorded** | **re-derived** — reproduces bit-for-bit |
| `stage4-aggregation` | 210,908 | **recorded** | **re-derived** — reproduces bit-for-bit |
| `stage1-baseline` | 119,950 | none, unrecoverable | **historical** — do not regenerate |
| `stage1-baseline-goldscope` | 119,950 | none, unrecoverable | **historical** — do not regenerate |
| `stage1-synthetic-answers` | 208,333 | none, unrecoverable | **historical** — do not regenerate |
| `stage3-control-pre-v6` | 208,332 | none, unrecoverable | **historical** — do not regenerate |
| `stage4-router` | — | **not applicable** | classifier only; touches no index |

### Why the historical four are kept and not regenerated

Each measured an index that **no longer exists**, so re-running the same command today would not
re-derive them — it would silently replace a measurement of one index with a measurement of a
different one, under the old name. That is precisely the failure this directory exists to prevent.

- **`stage1-baseline` / `stage1-baseline-goldscope`** — 232 QMSum meetings, 119,950 chunks, before
  the v6 reindex and before three determinism fixes. They are the evidence for the epic's most-cited
  result: corpus-wide nDCG@10 **0.1052** against **0.3296** with an oracle gold-file scope, i.e.
  *roughly two thirds of the loss is picking the wrong recording*. `stage1-baseline` is also
  `--control-name`'s default and the `--compare` target the docs name.
- **`stage1-synthetic-answers`** — 208,333 chunks, pre-v6 and pre-determinism-fix. Its synthetic
  rows differ from `stage3-control-pre-v6`'s over what is otherwise the same corpus (MRR −0.0106 on
  the `all` row), which is the reproducibility band those fixes closed. It also holds
  `answers-null-control.md`, the **0.0000 EM / 20 unanswered** floor that exists nowhere else and is
  what makes the 1.000 beside it a measurement rather than a tautology. That floor is structurally
  index-independent — the `none` answerer declines every query — so it needs no provenance.
- **`stage3-control-pre-v6`** — the *before* arm of the v6 A/B, and historical by definition: index
  v6 is what replaced it. Deleting it deletes the control for every Stage 3 delta.

**None is obsolete.** Nothing here was deleted.

### Their embedding model is unknowable, not merely unrecorded

The cluster cannot answer for them retroactively. All 210,908 documents carry
`embedding_model: "neural"` — #437's single UNKNOWN bucket, kept deliberately as *one* unknown
rather than backfilled with the current model, which would assert something nobody can know. The
only evidence for the historical four is circumstantial: a 384-dimension index and a configured
`huggingface/sentence-transformers/all-MiniLM-L6-v2`.

So the current verdict on **every** baseline, re-derived ones included, is `unattributed`. What the
re-derived four now record is not "which model", but the auditable fact that **nobody can tell** —
which is a claim a later comparison can check, where silence was not.

## `probe-chat-live-2026-08-20` — a different instrument, a different schema

Every baseline above is scored by `scripts/bench/benchmark_rag.py` against `retrieve_chunks`/
`retrieve_digests` in-process, and their `metrics.json` share one schema (`rows`, `qrels`, the
`index`/`retrieval` provenance blocks). `probe-chat-live-2026-08-20/metrics.json` is NOT that
schema — it comes from `scripts/bench/probe_chat_rag.py` (issue #72), which drives the **real chat HTTP
path** end to end against a **real LLM**, and its `metrics.json` carries `rows`/`summary`/`target`
as `tests/eval/harness/probe_metrics.py` defines them: per-turn query id, category, scope size,
files consulted, chunks used, retrieved count, warning codes, and the derived coverage ratio
(`files_consulted / scope_size`). **Do not diff it against a retrieval baseline** — different
instrument, different measures, not comparable row for row.

It records a 14-question run against `otfresh-ragmeas` and a Gemma vLLM instance
(`gemma-4-e4b`), converted offline from the raw probe output through
`probe_metrics.build_probe_results` — see `docs-site/docs/developer-guide/rag-evaluation.md`'s
"Live chat-RAG HTTP probe" section for the full write-up, including why no question text,
reference answer, or answer prose is present (QMSum licence ambiguity; `assert_no_prose` enforces
it). Headline finding: the four `multi_file` questions consulted **3/4, 3/4, 2/4, 2/4** of their
scoped files. Regenerate only by re-running the probe and re-converting through the same
function — never by hand-editing the numbers.

## `probe-ami81-shipped-defaults-2026-08-21` — the shipped-defaults answer baseline (#531)

Same probe instrument and schema as `probe-chat-live-2026-08-20`, superseding it as the
current control: the AMI-81 question set (25 single-specific + 25 single-general + 25
multi-file + 6 negative controls) against `otfresh-ragmeas` post-ELITR-injection (2,268
files), build `35213f11`, `gemma-4-e4b` at a 60k window, at the configuration #531 shipped
as the coded defaults — `candidate_pool` 48 / `final_chunks` 40 / `max_chunks_per_file` 12 /
rerank ON. 81/81 turns clean, negative controls 6/6, map coverage complete on all 52 turns
that carried one, multi-file offered coverage min 0.75 / 22 of 25 full. The judge-graded
floors pinned to this same run live in `tests/eval/test_acceptance_query_shapes.py` (its
judgements file is gitignored with the rest of `.rag-403/`; only these derived metrics are
committed). ⚠️ The corpus context matters: numbers here are not comparable to any run taken
before the ELITR-Bench injection — the injection alone moved the identical config's floor
score by ~40%.

⚠️ **Its `quote_fidelity` was measured under the OLD single `SNIPPET_CHARS=240` cap, applied to
BOTH chunk and digest citations alike (issue #832).** #832 gave digest citations their own,
wider cap (`DIGEST_SNIPPET_CHARS`, derived from `ingest_artifacts.sizing.DIGEST_SECTION_MAX_WORDS`)
because the plain 240-char cap truncated 100% of digest citations by construction. Any
`quote_fidelity` number from a post-#832 run is measured at a **different, per-kind** cap and is
therefore **not comparable** to this baseline's figure. This baseline's corpus (`otfresh-ragmeas`
post-ELITR-Bench-injection) no longer exists on this host — **do not attempt to regenerate or
re-run it**; the committed file here is left completely untouched.

## Other directories here (not covered by the table above)

These exist on disk and are not described individually by this file. What follows is only what the
directory contents and the repo's references establish; the provenance and status columns above do
not apply to them until someone assesses each.

| directories | what they hold |
|---|---|
| `miracl-es-english`, `miracl-es-multilingual`, `miracl-es-bm25-default-506`, `miracl-es-bm25-nostem-506` | `metrics.json`/`metrics.md` for the MIRACL Spanish retrieval corpus (the first two are named in `docs-site/docs/developer-guide/rag-evaluation.md`; the `-506` pair carry the issue number in their name) |
| `probe-523-*`, `probe-ctxexp-clean-00229bdf` | Chat-probe outputs (`metrics.*` plus `traceability.*`); the `523` names refer to issue #523 |
| `probe-532-control`, `probe-532-armd`, `probe-532h-*` | Chat-probe outputs for the issue #532 hybrid-summary experiment arms (see `docs/design/532_hybrid_summary_synthesis_plan.md` and `docs/design/532_gpu_run_runbook.md`); `probe-532h-compare` and `probe-532h-compare-tool` hold arm-comparison results (`scripts/bench/compare_probe_arms.py`) |
| `probe-532-oracle` | Output of the offline content oracle (`scripts/bench/overview_content_oracle.py`): `oracle.json`/`oracle.md` |
| `probe-ami81-candidate-pool-fix-2026-09-21`, `probe-ami81-corpus-scale-2026-09-21`, `probe-ami81-shipped-defaults-2026-08-21` | AMI-81 chat-probe runs; the last is described in its own section above, the corpus-scale one in `rag-evaluation.md` |
| `probe-chat-live-2026-08-20` | Described in its own section above |

The `probe-*` directories that hold `metrics.json` come from the chat-probe instrument
(`scripts/bench/probe_chat_rag.py`), not from `benchmark_rag.py`, so they follow the probe schema and must not be diffed against a
retrieval baseline. `ls backend/tests/eval/baselines` is the current inventory.

## Re-deriving one

```bash
./opentr.sh bench rag --fresh rag403 --corpus qmsum --corpus synthetic --control-name stage4-control
```

`runinfo.json` is gitignored on purpose: it holds elapsed seconds, which cannot be byte-identical
across runs and is therefore outside the claim. `metrics.json`, `metrics.md` and `answers.md` are
byte-identical across runs over an unchanged index — verified, not assumed.
