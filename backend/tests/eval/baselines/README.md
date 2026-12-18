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

The historical four measured an index that no longer exists, so they are kept as evidence and
never regenerated. Every baseline's embedding model is unknowable (`unattributed`), not merely
unrecorded. The `probe-*` directories come from the chat-probe instrument
(`scripts/bench/probe_chat_rag.py`), follow a different schema and must not be diffed against a
retrieval baseline. The reasoning, the probe write-ups and the traps are in
[RAG evaluation](../../../../docs-site/docs/developer-guide/rag-evaluation.md) and
[`../CLAUDE.md`](../CLAUDE.md). `ls backend/tests/eval/baselines` is the current inventory.

## Re-deriving one

```bash
./opentr.sh bench rag --fresh rag403 --corpus qmsum --corpus synthetic --control-name stage4-control
```

`runinfo.json` is gitignored on purpose: it holds elapsed seconds, which cannot be byte-identical
across runs and is therefore outside the claim. `metrics.json`, `metrics.md` and `answers.md` are
byte-identical across runs over an unchanged index — verified, not assumed.
