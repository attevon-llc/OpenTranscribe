---
title: "RAG stack: standard patterns and what we wrote"
description: The retrieval, evaluation and serving packages behind RAG chat, how packages are chosen and rejected, and the parts written in-house with reasons.
---

Part of [RAG design and validation](./rag-design-and-validation.md).

## The stack: standard patterns, named — and what we wrote ourselves

Nothing here is an invention where an established pattern exists. This table is the map, so that
nobody re-implements a solved problem and everyone can tell which parts are deliberately ours.

### Retrieval and search

| What it does | Industry name | What actually runs it |
|---|---|---|
| keyword scoring | **BM25** | OpenSearch, native |
| semantic scoring | **dense / kNN vector retrieval** | `all-MiniLM-L6-v2` (384-dim), by default computed app-side (`SEARCH_EMBEDDING_PROVIDER=remote`, #1232) by the engine's `/v1/embeddings`, or from one text-embeddings-inference server per served model; the legacy `opensearch` provider runs it **inside OpenSearch** via ML Commons. The remote provider lets each tenant (the personal scope or one organization) use its own model: one vector **space** per model fingerprint, a tenant reads exactly one, moved with a copy, verify, flip and a rollback window ([Embedding spaces](../operations/embedding-spaces.md)) |
| combining the two | **hybrid search + Reciprocal Rank Fusion** | OpenSearch `score-ranker-processor`, `rank_constant` 30 |
| retrieve a small unit, answer from a bigger one | **parent-document / small-to-big retrieval** | the Stage 2 digest tier — a per-file extractive summary indexed alongside chunks |
| summarise more documents than fit in a context | **map-reduce summarization** | Stage 4, two levels over digests |
| send different question types down different paths | **query routing** | Stage 4 rules router |
| rescore the top-k with a stronger model | **two-stage retrieve-then-rerank** | Stage 5, cross-encoder, licence-checked |
| resolve "what about him?" against history | **conversational query rewriting** | shipped |
| exact counts and lists | **aggregation, not generation** | OpenSearch aggregations / Postgres — never an LLM counting |

### Evaluation

| What it does | Industry name | What actually runs it |
|---|---|---|
| ranking metrics | **nDCG@k, recall@k, MRR** | `pytrec_eval_terrier` — the NIST `trec_eval` C implementation, isolated in `requirements-eval.txt` for a licence reason |
| significance | paired tests, bootstrap | `scipy.stats` |
| ground truth | **qrels** | QMSum's human judgements; synthetic gold known by construction |

### Serving

| What it does | What runs it |
|---|---|
| local LLM serving | **vLLM**, OpenAI-compatible (Gemma 4 E4B AWQ 4-bit in testing) |
| LLM-free testing | `scripts/test/mock-llm-server.py` — real OpenAI-compatible server, canned tokens only |

### Packages: how we choose, and what we rejected

The standing rule is **do not hand-roll what a package already does well**, qualified by **do not
import a framework to obtain a control-flow pattern**. The test we apply, in order:

1. **Does the package do genuinely hard work?** Format parsing, tokenization, ranking metrics,
   embeddings, OCR — yes. Fan out N calls and combine the results — no.
2. **Does it duplicate a layer we already run?** Our embeddings run behind one provider seam
   (`services/embeddings`: app-side by default, or inside OpenSearch via ML Commons), and fusion
   is OpenSearch-native. A framework that brings its own vector store and
   retriever adds a second implementation of a layer we already have.
3. **What does it cost the published image?** We publish containers. Dependency weight and
   licence are release concerns, not preferences.
4. **Is the licence compatible with publishing?** Not just with using. See `trec_eval` below.

:::warning[trec_eval is an eval-only dependency for a licence reason, not a size one]
Its C sources carry a "research, non-commercial purposes" header, and **we publish images**. It
lives in `backend/requirements-eval.txt`; every module that uses it imports lazily and every test
`importorskip`s it with that reason recorded. Never move it into `requirements.txt`.
:::

#### Rejected packages, and the specific reason

These are recorded so they can be overruled with evidence rather than re-argued.

| Package | Rejected because |
|---|---|
| **LangChain** summarization chains | Three reasons, in increasing order of how much they cost us. (a) It brings a framework to obtain a control-flow pattern — fan out N calls, combine the results — which is test 1. (b) The classic chains (`load_summarize_chain` with `stuff` / `map_reduce` / `refine`) are **deprecated in favour of LangGraph**, so adopting them means adopting a migration we did not need. (c) The decisive one: **every chain assumes the map step is an LLM call.** Ours is not — the per-file map output is the extractive digest, computed deterministically at ingest, which is exactly what makes a summary over 1,000 recordings cost zero map-time work. A chain cannot express "the map already happened", so adopting one would have meant paying for the thing the design exists to avoid. We reuse the *shape* (bounded thread pool, pre-filled error slots, index-keyed results) and none of the code. |
| **LlamaIndex** response synthesizers | Duplicates a layer we already run (test 2): its value is ingestion, vector stores, and retrievers, and ours live in OpenSearch. We adopt its **vocabulary** — `tree_summarize`, `DocumentSummaryIndex` — and name our components accordingly. |
| **`semantic-router`** | Routes by embedding similarity, i.e. a client-side encoder call per turn **on the critical path**; and its base dependencies pull `litellm` + `openai` + `aiohttp` + `tiktoken`. Our routing requirement is explicitly rules-first with zero LLM calls before retrieval on turn 1. |
| **RAPTOR** (for now) | Genuinely additive and not rejected on principle — see below. Deferred until it can be measured against a Stage 4 baseline that does not yet exist. |

### What we wrote ourselves, and why

Three things have no off-the-shelf equivalent that respects **speaker boundaries**, which is the
whole point of transcript RAG:

- **Speaker-turn chunking.** Every generic chunker splits on characters, tokens or sentences. A
  fixed window over a conversation straddles speakers, and the moment it does, speaker attribution
  in an answer becomes a guess and the Speakers filter stops being exact.
- **Rename propagation into the index.** Chunks snapshot the speaker's display name at index time.
  Renaming a speaker in Postgres has to reach every chunk, or a speaker-scoped question silently
  returns nothing (this was a real bug — [#405](https://github.com/attevon-llc/OpenTranscribe/issues/405)).
- **Timestamp-anchored citations.** A citation carries `start_time`/`end_time` so it deep-links to
  the moment, not just the file.

Two more are ours **provisionally**, not on principle — the extractive digest (TextRank over a
TF-IDF sentence graph) and keyphrase extraction (RAKE-shaped), both written on `numpy` + `nltk`
because those are already hard dependencies. `sumy`, `pytextrank`, `yake` and `keybert` all exist,
and swapping to one is a live question weighed against adding dependency surface — tracked, not
assumed settled.
