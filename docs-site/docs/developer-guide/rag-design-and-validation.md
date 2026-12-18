---
title: RAG — Design Decisions and How We Validated Them
description: Why corpus-scale retrieval is built the way it is, what we rejected, and the measurement traps that nearly produced fake wins
---

Three pages cover retrieval, and they answer different questions:

| Page | Question |
|---|---|
| [RAG Chat (Internals)](./rag-chat.md) | How does the pipeline **work**? |
| [RAG Evaluation Methodology](./rag-evaluation.md) | How is quality **measured**, and how do you reproduce a number? |
| **This page** | **Why** is it shaped this way, what did we reject, and what nearly fooled us? |

This one is a narrative. It is the page to read before proposing a change to retrieval, because
most of the obvious changes have already been tried, measured, or explicitly ruled out — and
because several of the numbers that would have justified them turned out to be artefacts.

:::info[What is live]
Hybrid retrieval (BM25 plus kNN, fused with Reciprocal Rank Fusion), the per-file digest tier, the
v6 index, the query router with map-reduce and aggregation, and a cross-encoder reranker are all
shipped. The index version is `TARGET_INDEX_VERSION` in
`app/services/ingest_artifacts/index_mapping.py`; the base prompt's rules are the `_RULE_*`
constants in `app/services/chat/prompting.py`. Read those rather than trusting a count on this page.
:::

## The architecture, in plain language

### Retrieval is hybrid, and hybrid means rank fusion

A question is answered from **speaker-turn chunks** of your transcripts, found two ways at once:

- **BM25** — classic keyword scoring. Excellent at rare literal strings: a ticket number, a
  product code, a surname.
- **kNN vector search** — an embedding model (default `all-MiniLM-L6-v2`, 384 dimensions, running
  *inside* OpenSearch) puts semantically similar text near each other. Excellent at paraphrase,
  useless at a string it has never seen.

The two result lists are combined with **Reciprocal Rank Fusion**: each document scores
`1 / (k + rank)` in each list, and those are summed, with `k = 30`
(`SEARCH_RRF_RANK_CONSTANT`).

RRF fuses **ranks, not scores**, which is the entire reason to use it. BM25 scores and cosine
similarities are not on a comparable scale, and normalising them requires choosing a
normalisation — min-max over the page, over the corpus, z-scores — each of which is a tuning
parameter that silently changes results as the corpus grows.

:::note[The alternative is being measured, not assumed]
Score-based fusion may well beat RRF here. The decision recorded in
[issue&nbsp;#363](https://github.com/attevon-llc/OpenTranscribe/issues/363) is **to measure it
before switching**, which is why Stage 5 exists and why it needs a second search-pipeline id
plumbed through before any A/B is possible. "RRF is the standard choice" is not evidence.
:::

### Chunking follows speaker turns, not a word window

`chunk_transcript_by_speaker_turns` groups consecutive segments from the same speaker into one
turn, then splits over-long turns at sentence boundaries with a sliding window
(chunk size 200 and overlap 40 by default; both are admin settings under Settings, Search, Transcript chunking, and a change applies to files indexed afterwards, so reindex to apply it to the rest).

**Why turns and not fixed windows:** a fixed 200-word window over a conversation straddles
speakers. The moment it does, speaker attribution in an answer becomes a guess, and the
Speakers scope filter — retrieve only what *this person* said — stops being exact. The whole
value of transcript RAG over generic document RAG is that the corpus has structure; chunking
across that structure throws it away.

**The cost is real and measured:** chunk documents average **17 words**, because in conversation
one turn is usually one short chunk. That is a large part of what the baseline numbers below
measure, and it is production behaviour rather than a harness artefact.

Turn-bounded chunking is a **recorded decision not to relitigate** (#363). What is open is
whether documents — which have no turns — should chunk differently; the plan says yes, using a
sentence-boundary splitter for plain text and the parser's own chunker for PDFs.

### The summary / digest tier (Stage 2–3, built)

The single most useful thing the Stage 1 baseline established is **where the loss is**:

| Scope | nDCG@10 (all 1,576 QMSum queries) |
|---|---|
| Corpus-wide — what chat actually does | **0.1052** |
| Oracle: restricted to the query's own gold files | **0.3296** |

Handing the retriever the right meeting **triples** the score. Roughly two thirds of the loss is
therefore *file selection*, not passage ranking within a file — so tuning the reranker attacks
the smaller term, and a tier that helps pick the right file attacks the larger one.

That is the argument for digests: one extra document per file, summarising it, so a query can
match a file as a whole before competing at the passage level.

Design constraints that fell out of it:

- **Extractive, never generative.** TextRank over a tf-idf sentence-similarity matrix. No LLM, no
  model load — because a deployment with no `LLM_PROVIDER` set stays first-class
  (see [Working Without an AI Model](../user-guide/without-an-ai-model.md)). A digest tier that
  needed a model would make the whole no-LLM deployment unmeasurable as well as unfeatured.
- **Every digest sentence is verbatim and carries provenance** — segment ids and real timestamps —
  so a digest citation deep-links to when it was said, and so the redaction layer can re-mask it
  from cached spans rather than re-detecting.
- **Sectioned, sized to the embedding window, from a measurement.** The embedding model truncates
  silently past 128 word-pieces, so digest sections are sized from a measured ratio of word-pieces
  per word on real transcript text (~1.37) rather than a guessed word count. A digest that
  overflows the window is worse than no digest: the tail is silently not embedded.

### Query routing, map-reduce and aggregation (Stage 4, built)

Four question shapes fail differently, so they get different machinery:

| Shape | Example | How it is answered |
|---|---|---|
| lookup | "what did Dana say about pricing?" | Retrieval as today |
| multi-file | "what did we decide about pricing across all my calls?" | Retrieval + digests |
| summarize | "summarise the Q3 planning meetings" | Two-level map-reduce over per-file material |
| aggregation | "how many meetings mentioned the vendor contract?" | **Search aggregations or SQL — never an LLM counting** |

**The router is rules, not a model.** A lexicon over the original and rewritten query plus
structural signals (how many files are in scope, is a speaker filter set, is there a quoted
phrase). Sub-millisecond and deterministic. Where an LLM signal helps, it is piggybacked onto the
follow-up rewrite call that is already being paid for — the rule is **never make a routing-only
LLM call**, because that would put a provider round-trip in front of features that must work
without a provider.

**Aggregation never asks a model to count.** Counts and coverage come from an OpenSearch
cardinality aggregation; "which speakers discussed X" from a terms aggregation; enumerations from
Postgres over stored summary JSON; and "who talked most" from the Stage 2 facts table. An LLM, at
most, phrases the result.

One hard constraint shapes all of it: **aggregations must not be issued against a hybrid query
body.** OpenSearch 3.4 throws `ArrayIndexOutOfBoundsException` inside `score-ranker-processor`
when cardinality aggregations meet hybrid + collapse + RRF. That is why the aggregation path is a
separate `size: 0` search rather than an extra clause on the existing one — and why the same rule
binds the evaluation harness.

## What we rejected, and why

Recording rejections is cheaper than rediscovering them.

| Rejected | In favour of | Reason |
|---|---|---|
| One index with a `knn_vector` field per model | One index family per model (a space) | A field cannot be dropped, so retiring a model would leave dead vectors until a rebuild; moving a tenant would rewrite every document of the tenant in a shared index; and the index could no longer record the one model its vectors came from, which is what makes a mixed index detectable |
| One index per tenant | Tenants that use the same model share a space | The shard count would grow with every organization, against the cluster's per-node shard limits |
| Merging or mixing scores across embedding models | One model per tenant; a query never touches a second space | Two models' vectors are not comparable: on 206 judged MIRACL Spanish queries, multilingual vectors queried with the English model's embeddings scored nDCG@10 0.4386 against 0.6570 and 0.7618 for either model on its own (committed baselines `tests/eval/baselines/miracl-es-*`) |
| Triton or Infinity as the embedding server | text-embeddings-inference, one container per model | Triton has no tokenizer, so tokenization would move into a Python backend or the client, and it would be a second CUDA owner on the engine's card; Infinity is under a source-available licence that needs a review for an AGPL product |
| `ranx` as metric engine | `pytrec_eval_terrier` | Tie-break by dictionary insertion order — not reproducible. Also +445&nbsp;MB and 13 top-level packages including pandas, which this repo deliberately removed |
| `sklearn.ndcg_score` | same | Its dense input shape cannot express "retrieved but unjudged", which is most of a real run |
| BEIR's `EvaluateRetrieval` | same | It is a wrapper over `pytrec_eval_terrier`; the dependency buys nothing |
| `semantic-router` | ~120 lines of rules | Its base dependencies drag `litellm` / `openai` into a product whose no-LLM deployment is a first-class mode |
| LangChain `map_reduce` chains | Our own reducer | The reducer must not import the app's prompt-manager layers; a framework chain cannot honour that constraint |
| GraphRAG / a knowledge graph | Hybrid + metadata | Measured, not aesthetic: on a 39,190-artifact enterprise benchmark, structured-metadata retrieval scored 32.96 and plain hybrid 20.61, while a GraphRAG variant scored 10.31 — at 100–2000× the indexing cost, and one published measurement of 331,375 tokens per global-search query against 879 for vanilla RAG |
| Chunk-level metadata facets | Document-level only | Document-level metadata measured as a clear win; chunk-level measured as a small negative |
| An off-the-shelf RAG server (Open WebUI, Dify, Onyx, Morphik) | Building on our own index | Each duplicates four subsystems we already own to supply the one we lack — and every candidate that could talk to our OpenSearch is licence-blocked for an AGPL project (branding riders, multi-tenant prohibitions, enterprise code inside the official images, or a revenue-capped BSL grant) |

## Deliberately not built — and the evidence gate each one needs

Different from the table above: these are not measured negatives, they are things nobody has
measured yet, on purpose. Recording the gate is what makes "we chose not to" recoverable — a
future reader can check whether the gate is now met, instead of re-proposing the idea blind and
re-discovering the reasons in this document from scratch.

| Deferred | What it would add | The gate |
|---|---|---|
| Per-language sub-indices inside one tenant | Several embedding models under one tenant, with a query fanned out and the results merged across spaces | A real tenant whose files are heterogeneous in language **and** a measured nDCG loss on Tier A multilingual corpora for the best single multilingual model against per-language models **and** a merging method (rank fusion across spaces, never score mixing) that beats the single model on both QMSum and MIRACL. Until then a tenant has one model and the language-mix suggestion on the organization card only recommends the multilingual model |
| Topic-granularity second chunk plane | A third `doc_type` between `chunk` and `digest`, segmented by topic rather than speaker turn | A measured nDCG/recall win over the existing two-plane structure on a query class that specifically needs topic-level retrieval, large enough to justify a third additive-mapping plane, its own reindex cost, and a third predicate to get wrong (see the three-predicate trap in `services/search/CLAUDE.md`'s "Index v6" section) |
| Neural sparse third leg | OpenSearch neural sparse search fused alongside the existing BM25 + dense legs | A measured win over the current two-leg RRF fusion on **both** standard corpora (QMSum and synthetic) — the bar the ten already-measured fusion arms failed to clear (see "MEASURED: RRF stays" above); a third leg needs to beat that bar, not merely add a plausible-sounding signal |
| Action-item embeddings | Embedding `action_items`/`key_decisions` as their own retrievable unit, rather than reading them from `summary_data`/`file_facts.keyphrases` the way `chat/recurrence.py` does today | A measured recall improvement for action-item-specific queries against the current digest/recurrence read path, weighed against the write amplification of a fourth document kind and the loss of the no-LLM degraded mode recurrence detection has today  |
| GraphRAG | A knowledge graph over entities/relations | **Standing NO, already measured** — not merely deferred. See "What we rejected, and why" above: 32.96 (structured metadata) vs 20.61 (plain hybrid) vs 10.31 (GraphRAG) on a 39,190-artifact benchmark, at 100–2000× the indexing cost. Reopening this needs a fundamentally different graph-construction method **and** a corpus where the dominant query type is genuinely relational, not topical — not a re-run of the same measurement |
| Boost vs. second leg for speaker mentions | Folding a resolved speaker mention into the main query as a score boost or hard filter, instead of `chat/speaker_resolver.py`'s current design — a resolved mention feeds a **parallel** second retrieval leg (`speaker_focus_names`), unioned with the main leg's results, never narrowing it | A measured precision/recall comparison against the current second-leg design on speaker-attributed queries, showing a boost/filter approach recovers recall the second leg misses without the false-positive risk a hard filter adds when resolution is ambiguous (the resolver already declines to guess — `ChatWarningCode.AMBIGUOUS_SPEAKER` — rather than mis-resolving) |
| The `speaker_id` filter flip | Filtering chat's speaker axis by the numeric `speaker_id`/`profile_id` fields instead of an exact `terms` match on the `speaker` display name, closing the #405 rename-fragility (a chunk not yet rewritten after a rename is unreachable under the new name) | `survey_speaker_id_coverage()` (`services/search/index_admin.py`) shows coverage near 100% on a real deployment's corpus. The fields are lazy-backfilled — coverage starts near 0% on any existing deployment — so flipping the filter before coverage is high would silently drop under-covered chunks from every speaker-filtered query, the opposite of the fix's purpose |
| CJK segmenter dependency | A real scriptio-continua segmenter (jieba / sudachipy / pythainlp / similar) for speaker-mention candidate extraction, replacing `speaker_resolver.py`'s current maximal-same-script-run + prefix/fuzzy-match approach | A measured precision/recall comparison of name-mention extraction on a labeled CJK/Thai corpus showing the current run-based approach materially under- or over-extracts. Even if met, the dependency would need to ship **opt-in** (a document-sidecar-shaped seam), not required — `backend/tests/unit/chat/test_laptop_deployment_invariant.py` pins that the laptop/home-server tier needs no new required model or heavy dependency, and this gate does not override that invariant, it is subordinate to it |

The traps: see [RAG traps and the guard for each](./rag-traps.md).

## What we still cannot claim

- **The committed Stage 1 baseline predates the total-order fix.** It is a valid control for
  everything measured on the same index, but it cannot be compared against anything produced after
  that fix; it owes a regeneration before Stage 2 or 3 reports a delta.
- **No answer-quality number exists anywhere.** Everything above measures retrieval. Nothing yet
  scores whether an answer is faithful to what it cites.
- **Reranker latency is now observed, but not yet benchmarked.** GH #514's query trace reports
  a per-stage `ms` on every node, and the first real turn it ran against put the cross-encoder at
  **7,120 ms of an 8,194 ms turn — 87% of the wall clock** (48 candidates, `rerank_max_pairs=50`,
  CPU, cold). That is one turn on one machine, so it is an observation rather than a benchmark:
  it does not separate model load from scoring, and a warm process would look different. What it
  does establish is that the reranker is the dominant cost of a turn, which nothing previously
  showed — and the instrument to measure it properly now exists on every turn rather than needing
  a bespoke harness. #363's open question (does reranking help on English?) still needs #463.
- **Publishable retrieval quality rests on QMSum.** The other permissively-licensed corpora
  contribute realism, multilingual coverage or long-context — not additional English
  meeting-retrieval judgements.
- **Mixed transcript + document retrieval quality cannot honestly be claimed as a benchmark
  result** when documents ship: no public dataset provides ground truth for it. The defensible
  framing is per-type quality on public benchmarks plus a constructed, fully-specified gate.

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

## Related

- [RAG Evaluation Methodology](./rag-evaluation.md) — corpora, metric definitions, and how to
  reproduce every number here
- [RAG Chat (Internals)](./rag-chat.md) — the pipeline as it exists today
- [Working Without an AI Model](../user-guide/without-an-ai-model.md) — the no-LLM deployment these
  decisions protect
