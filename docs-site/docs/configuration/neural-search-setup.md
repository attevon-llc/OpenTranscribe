---
---

# OpenSearch Neural Search Setup

Neural search enables AI-powered semantic search capabilities in OpenTranscribe, allowing users to find transcripts based on meaning and context rather than just keywords.

## Overview

**What is Neural Search?**

Neural search uses machine learning embeddings to understand the semantic meaning of text. Instead of matching keywords, it finds conceptually similar content across transcripts.

**Examples:**
- Search for "financial reporting procedures" finds mentions of "quarterly earnings calls" and "budget reviews"
- Search for "meeting organizer" finds references to "facilitator", "moderator", "lead coordinator"
- Search for "action items" finds TODO discussions even if the word "action" isn't used

**Why It Matters:**
- Improves recall by finding related content traditional search misses
- Works across synonyms, paraphrases, and different phrasings
- Complements full-text search for comprehensive coverage

:::tip[Hybrid Search]
OpenTranscribe combines BM25 full-text search with neural search using Reciprocal Rank Fusion (RRF). This gives you the speed of keyword search plus the intelligence of semantic search.
:::

Semantic-only results are filtered: those in the lowest 20% of the semantic score range are suppressed (`SEARCH_SEMANTIC_SUPPRESS_RATIO`) and the rest must exceed a minimum score (`SEARCH_HYBRID_MIN_SCORE`), so low-confidence semantic matches do not dilute precise keyword results.

## Prerequisites

Nothing to set up on a default install. Search embeddings are computed by the engine
(`SEARCH_EMBEDDING_PROVIDER=remote`, the default, with `SEARCH_EMBEDDING_REMOTE_URLS` blank): it
serves `all-MiniLM-L6-v2` from the pinned `embed-minilm-l6` set that `./scripts/ops/download-models.sh`
installs with the engine's other models (on the engine's card, or its CPU on a host without one). OpenSearch stores the vectors and runs the
nearest-neighbour search; it does not run a model, download one, or need extra heap for one.

Two other arrangements exist:

- **Your own embedding server** (for example text-embeddings-inference) for another model or more
  throughput: see [Computing Embeddings Outside OpenSearch](#computing-embeddings-outside-opensearch).
- **The legacy `opensearch` provider** (`SEARCH_EMBEDDING_PROVIDER=opensearch`), where OpenSearch's
  ML Commons plugin runs the model on CPU inside the OpenSearch JVM. It adopts a model the cluster
  already has and never downloads one; the model then costs OpenSearch heap (1 GB runs the default
  model, 2 GB every English model), see
  [Performance Tuning](../operations/performance-tuning.md#opensearch-heap-what-it-is-actually-for).

## Available Models

The catalog lists seven embedding models. The engine serves the default, `all-MiniLM-L6-v2`;
any other needs an embedding server that serves it (see Step 3). Each was verified to return its
declared dimension, and the list matches the models OpenSearch's own pretrained registry provides,
so the legacy `opensearch` provider can register the same ones.

| Model | Tier | Dim | Languages |
|---|---|---|---|
| `all-MiniLM-L6-v2` *(default)* | Fast | 384 | English |
| `all-MiniLM-L12-v2` | Fast | 384 | English |
| `multi-qa-MiniLM-L6-cos-v1` | Fast | 384 | English |
| `paraphrase-multilingual-MiniLM-L12-v2` | Fast | 384 | 50+ |
| `all-mpnet-base-v2` | Balanced | 768 | English |
| `all-distilroberta-v1` | Best | 768 | English |
| `distiluse-base-multilingual-cased-v1` | Best | 512 | 15 |

Sizes, measured cross-lingual scores, and the warning about adding a model live in the
[Admin Panel guide](../user-guide/admin-search-and-data.md#embedding-model-selection).

:::info[Every model has its own vector space]
Vectors from two models cannot be compared, so the vectors of each model are kept in their own
*space* and a tenant (the personal scope, or one organization) reads one space. Changing a
tenant's model re-embeds all of its documents into the new space while search keeps using the old
one, then switches over; the old copy is kept for a rollback window. Several models can be served
at once and each tenant picks one. All of that needs the `remote` provider: see
[Embedding spaces and model moves](../operations/embedding-spaces.md).
:::

The default, `all-MiniLM-L6-v2`, is the smallest and fastest; choose a multilingual model such as `paraphrase-multilingual-MiniLM-L12-v2` (50+ languages, same 384 dimensions) for non-English deployments.

## Configuration Steps

### Step 1: Open Search & Indexing

1. Sign in as an administrator
2. Open **Settings**, then **Data & Storage**, then the **Search & Indexing** tab
3. The page shows the index **Health** chip, the **Model** chip, and the re-index controls, then the embedding model screens (**Served models**, **Spaces**, **Personal scope model**, **Models organizations may choose** and **Runs**)

### Step 2: Neural search is on by default

Neural search is controlled by `OPENSEARCH_NEURAL_SEARCH_ENABLED` (default `true`; `false` falls back to keyword-only search). There is no on/off toggle in the page. At startup the backend checks that the embedding provider answers and creates the index; with the default provider no model is registered in OpenSearch.

:::warning[Neural search is degraded]
If the model cannot be prepared, the page shows a **Neural search is degraded** banner with the last error and the time of the next automatic retry. Keyword search keeps working. With the default provider, check that the engine is ready (`./opentr.sh engine healthcheck --ready`); under the legacy `opensearch` provider a common cause is too little OpenSearch JVM heap.
:::

### Step 3: Choose an Embedding Model

The Settings page no longer has a single model dropdown with **Apply & Re-index**. A model change is a *move* of one tenant, shown in the **Runs** panel, and it needs a model that an embedding server serves:

1. Keep `SEARCH_EMBEDDING_PROVIDER=remote` (the default) and list the servers in `SEARCH_EMBEDDING_REMOTE_URLS`, for example by starting the stack with `./opentr.sh start dev --with-embeddings=a,b` (see [Computing Embeddings Outside OpenSearch](#computing-embeddings-outside-opensearch) and [TEI embedding server](../operations/embeddings-server.md)). Without it, the page shows a banner and every move is refused.
2. Under **Personal scope model**, pick a served model and click **Move to this model**, then confirm. Search keeps using the current model until the move finishes.
3. To let organization administrators choose their own model, tick the models under **Models organizations may choose** and save. Until a list is saved they can only keep the personal scope's model.

Under the legacy `opensearch` provider the deployment has one space and the page offers no model change. A whole-deployment rebuild with another model, once that model is registered and deployed in OpenSearch, remains an administrator API call (`POST /api/search/rebuild` with `model_name`; the neural model endpoints are under `/api/search/models/neural`).

:::note[Initial setup]
Under the legacy `opensearch` provider, deploying a model can take several minutes. Monitor the OpenSearch and backend logs (`./opentr.sh logs opensearch`) if it seems stuck.
:::

## Performance Tuning

### Embedding batch size

With the default provider the app sends text to the engine, at most `SEARCH_EMBEDDING_INFLIGHT` (default 2) calls at once per process, and writes the vectors. Chunks per bulk request are set by `SEARCH_BULK_BATCH_SIZE` (default 100). Under the legacy `opensearch` provider the model runs inside OpenSearch's ingest pipeline and `SEARCH_NEURAL_BATCH_SIZE` (default 5) sets the documents per embedding call; lower both if OpenSearch runs out of heap while indexing. They are listed in [Environment Variables](./environment-variables.md#search-and-indexing-tuning).

### Hybrid Search Pipeline

```mermaid
flowchart TD
    Query([User Search Query]) --> BM25 & Neural

    subgraph BM25["BM25 Full-Text Search"]
        BM25a[Tokenize query] --> BM25b[TF-IDF scoring]
        BM25b --> BM25c[Ranked results]
    end

    subgraph Neural["Neural Embedding Search"]
        Na[Embed query\n(engine by default)] --> Nb[HNSW approximate\nnearest neighbor]
        Nb --> Nc[Cosine similarity\nranked results]
    end

    BM25c & Nc --> RRF["Reciprocal Rank Fusion (RRF)\nscore = 1/(k + rank)"]
    RRF --> Filter[Score filtering &\nweak result suppression]
    Filter --> Results([Merged Ranked Results])
```

### Hybrid Search Strategy

OpenTranscribe uses **Reciprocal Rank Fusion (RRF)** to combine results:

**How It Works:**
1. BM25 full-text search returns top matches
2. Neural search returns semantically similar results
3. RRF merges rankings for balanced relevance

**RRF Formula**: `score = 1/(k + rank)`, with `k` = `SEARCH_RRF_RANK_CONSTANT` (default 30)

**Example:**
- User searches: "quarterly business review"
- BM25 finds: "Q3 earnings call", "financial summary report"
- Neural finds: "performance assessment meeting", "progress update discussion"
- Merged results show all related content

**Tuning:** there are no BM25 or neural weights in the Settings UI. The fusion strategy and its parameters (`SEARCH_FUSION_STRATEGY`, `SEARCH_RRF_RANK_CONSTANT`, `SEARCH_RRF_WINDOW_SIZE`, `SEARCH_COMBINATION_WEIGHTS`, ...) are environment-only measurement knobs; RRF is the default because no alternative won in testing. See [Environment Variables](./environment-variables.md#fusion-strategy--measurement-knobs-deliberately-env-only) before changing any of them.

## Reindexing Transcripts

A model change on the Settings page is a move and re-embeds the tenant's documents by itself; progress is the run's status in the **Runs** panel. **Re-index All Transcripts** is for rebuilding the index with the model already in use:

### Automatic Batch Indexing

1. Go to **Settings**, then **Data & Storage**, then **Search & Indexing**
2. Click **Re-index All Transcripts**
3. The page shows progress while re-indexing runs, and a **Stop** button

### Progress Monitoring

- Progress and the last re-index time are shown on the **Search & Indexing** tab
- View logs: `./opentr.sh logs opensearch`
- Task state: Flower at `http://localhost:5175/flower`
- Speed depends on the model and CPU; measured about 3.2 documents/second for the multilingual model on the OpenSearch CPU node

:::note[Large Indexes]
For thousands of transcripts, reindexing runs in the background and search stays available, using keyword-only mode while re-indexing is in progress.
:::

### Incremental Indexing

New transcripts are automatically embedded when uploaded. Only use **Re-index All Transcripts** when:
- Neural search was previously disabled
- Recovering from indexing errors

### Recovering Text-Only Files From a Neural Search Outage

If the neural search backend is briefly unavailable (a slow or cold OpenSearch ML boot), files
transcribed during that window are indexed as full-text only — they have no embedding vector and
are excluded from neural/hybrid search until re-embedded.

**The bootstrap itself self-heals automatically.** A background task retries neural search
availability on a backoff, so new uploads resume getting embeddings again without any admin
action once the backend recovers.

**Files already indexed during the outage need one manual step.** They don't get an embedding
added later on their own. To recover them:

1. Go to **Settings** → **Data & Storage** → **Search & Indexing**
2. If any files were left text-only, a banner reports the affected file count (separate from the
   "neural search degraded" bootstrap banner — a file can be stuck here even after the backend
   itself has fully recovered)
3. Click **Re-embed Degraded Files**
4. Confirm in the dialog, which shows the file and user counts affected
5. Progress reports through the same reindex notification as **Re-index All Transcripts**

:::note[Several organizations]
The re-embed covers every tenant's files, so on a deployment that hosts several organizations it
needs a super admin, and any other administrator's preview counts only the files listed to them.
A single-tenant deployment lets every administrator run it.
:::

:::note[Large Backlogs]
The preview can be truncated on very large backlogs. If the banner says so after a re-embed
completes, run **Re-embed Degraded Files** again to catch the remaining files.
:::

## Frontend Features

### User Search Interface

The search page has two modes:

- **Smart** (default): semantic plus keyword search, ranked by RRF. A **Semantic on** indicator shows when the neural model is active.
- **Exact**: keyword-only search for exact matches.

When the neural model is not deployed the page shows **Keyword only** and Smart mode behaves as keyword search. Filters (speaker, date, tags, collections) apply to both modes. Results found only through meaning carry a **Semantic** badge; results matched both ways are marked as such.

:::note[Admin Setting]
Model selection is an administrator feature: the platform administrator under Settings, Data & Storage, Search & Indexing, and an organization administrator on the **Search model** card when that capability is on. Users only see the results.
:::

:::note[Several organizations]
Everything that rebuilds, repairs or reconfigures the search index for the whole deployment acts
on every organization's data at once: **Reindex All Transcripts**, stopping a reindex, index repair, moving the personal scope to another embedding model, saving the allow-list, and registering, deploying or undeploying a neural
model. On a deployment that hosts several organizations these need a super admin; any other
administrator receives a 403 and nothing runs. A single-tenant deployment lets every
administrator run them. Viewing status, index health and the model list is unchanged.
:::

## How it works

By default the engine computes every vector: the backend sends each chunk's text to the engine's
`POST /v1/embeddings` while indexing, and the query's text at search time, and writes or searches
with the vectors itself, so no model runs in the backend or in OpenSearch. Under the legacy
`opensearch` provider, OpenSearch's ML Commons plugin serves the model and an ingest pipeline
generates each vector while indexing. Vectors are stored in an HNSW index; keyword and
semantic results are merged with Reciprocal Rank Fusion. The index parameters and the search
administration endpoints (under `/api/search`) are in
[Neural search internals](#neural-search-internals).

## Troubleshooting

### Issue: Models Not Discovered

**Symptoms**: The model list on the Search & Indexing tab is empty, or **Served models** shows "No embedding model is served"

**Causes**:
- OpenSearch not running
- The engine not ready (default provider), or no model deployed in ML Commons (legacy `opensearch` provider)
- Network connectivity issue

**Solutions**:
1. Verify OpenSearch is running:
   ```bash
   ./opentr.sh status | grep opensearch
   ```

2. Check the engine, then (legacy `opensearch` provider only) ML Commons:
   ```bash
   ./opentr.sh engine healthcheck --ready
   ```

   ```bash
   curl -s http://localhost:5180/_plugins/_ml/models | jq .
   ```

3. Check backend logs:
   ```bash
   ./opentr.sh logs backend | grep -i "neural\|embedding"
   ```

4. Restart backend:
   ```bash
   ./opentr.sh restart-backend
   ```

### Issue: Embedding Generation Errors

**Symptoms**: Status shows "Error generating embeddings" or "Model failed to load"

**Error Messages & Solutions:**

| Error | Cause | Solution |
|-------|-------|----------|
| "Out of memory" / "Allocation failure" | Too little OpenSearch JVM heap for the model | Raise `OPENSEARCH_JAVA_OPTS` (Xms = Xmx) or pick a smaller model |
| "Model not found" / "not downloaded" | Model registration failed | Register and deploy it again (`POST /api/search/models/neural/{model}/register`, then `/deploy`) |
| "Timeout exceeded" | Model too slow | Use a faster model or lower `SEARCH_NEURAL_BATCH_SIZE` |

**Debugging Steps**:
1. Check OpenSearch logs:
   ```bash
   ./opentr.sh logs opensearch | grep -i error
   ```

2. Monitor CPU and memory (the embedding model does not use the GPU):
   ```bash
   docker stats opentranscribe-opensearch
   ```

3. Check the model status on Settings, Data & Storage, Search & Indexing: a banner explains a degraded model and its last error.

### Issue: Search Performance Problems

**Symptoms**: Search queries are slow or timing out

**Possible Causes & Solutions:**

| Symptom | Cause | Solution |
|---------|-------|----------|
| Slow hybrid search | Large index + heavy load | Check OpenSearch CPU and heap |
| Slow semantic search | Model too large | Move to a smaller model (all-MiniLM) |
| Timeout errors | Long request queue | Check OpenSearch load and the backend logs |
| High memory usage | Index too large | Raise the OpenSearch heap, consider archiving |

**Optimization Steps**:
1. Check index size:
   ```bash
   curl -s http://localhost:5180/_cat/indices?v | grep transcript
   ```

2. Compare **Exact** (keyword) and **Smart** (hybrid) mode on the same query to see which leg is slow.

### Issue: Memory Issues

**Symptoms**: "Out of memory", "Allocation failure", or crashes

**Quick Fixes**:
1. Reduce the embedding batch size in `.env`:
   ```bash
   SEARCH_NEURAL_BATCH_SIZE=2   # default 5
   ```

2. Move to a smaller model such as `all-MiniLM-L6-v2` (see Step 3)

3. Give OpenSearch more heap (Xms must equal Xmx) in `.env`:
   ```bash
   OPENSEARCH_JAVA_OPTS=-Xms4g -Xmx4g
   ```

### Issue: Reindexing Stuck

**Symptoms**: Reindex status shows "In Progress" for hours

**Solutions**:
1. Check background task queue: open `http://localhost:5175/flower`

2. Check container resources:
   ```bash
   docker stats opentranscribe-opensearch
   ```

3. Cancel (if needed): click **Stop** on the Search & Indexing tab (`POST /api/search/reindex/stop`)

4. Restart OpenSearch (`opentr.sh` has no single-service restart for OpenSearch, so this
   restarts everything):
   ```bash
   ./opentr.sh restart-all
   ```

## Offline & Airgapped Setup

Search embeddings come from the engine (`SEARCH_EMBEDDING_PROVIDER=remote`, the default), which loads its pinned models from the model cache. The installer and `scripts/ops/download-models.sh` no longer download an OpenSearch neural model, and OpenSearch has no `/ml-models` mount or `file://` model registration.

1. On an internet-connected machine, run the model downloader from a repository checkout:

   ```bash
   ./scripts/ops/download-models.sh ./models
   ```

2. Copy the whole `models/` directory to the offline machine (or use `scripts/build/build-offline-package.sh`, which does this for you) and set `MODEL_CACHE_DIR` to it.

3. Start OpenTranscribe. No network access is needed.

See [Offline Installation](../installation/offline-installation.md) for the complete air-gapped procedure.

:::note[Upgraded installs and `SEARCH_EMBEDDING_PROVIDER=opensearch`]
An install upgraded from an earlier release keeps the ML Commons model its cluster already has, and serves queries from it until the engine's parity check accepts. Choosing `SEARCH_EMBEDDING_PROVIDER=opensearch` adopts a model the cluster already has (or the one named by `OPENSEARCH_NEURAL_MODEL_ID` in managed mode). It never downloads or registers one: on a cluster with no model, neural search reports `degraded` and tells you to use the engine. An operator can still register a model from OpenSearch's own pretrained registry with the admin Register action.
:::

## Advanced Configuration

### Using Custom Models

Only the seven models listed under Available Models can be selected. A model that merely exists on Hugging Face fails registration in OpenSearch, so adding one needs code changes (the model catalog in the backend) and a verification run against a throwaway OpenSearch cluster, as described in the [Admin Panel guide](../user-guide/admin-search-and-data.md#embedding-model-selection).

### Computing Embeddings Outside OpenSearch

`SEARCH_EMBEDDING_PROVIDER` chooses where vectors are computed. Since v0.7.0 the default is
`remote`, and with `SEARCH_EMBEDDING_REMOTE_URLS` left blank the server is the engine's own
OpenAI-compatible `POST /v1/embeddings` (the engine at `OT_ENGINE_URL`, authenticated with the
engine's internal secret file; no ML Commons model is registered and no libtorch model is
downloaded). `opensearch` is the legacy path described above, kept for an install that chooses
it. To use your own server instead, list its URLs in `SEARCH_EMBEDDING_REMOTE_URLS` (and its key
in `SEARCH_EMBEDDING_REMOTE_API_KEY`); the engine's secret is never sent to it.
[text-embeddings-inference](https://huggingface.co/docs/text-embeddings-inference) stays a
supported operator choice (`./opentr.sh start dev --with-embeddings`). The app then sends precomputed
vectors and queries with `knn`, so indexing throughput scales with embedding servers instead of
the OpenSearch node. A server on the same host or compose network is the normal case.

Switching an existing index between `opensearch` and `remote` needs no re-embedding, and the app checks that: at startup (and on every bootstrap tick until it passes) it embeds
a fixed probe set with the new provider and with the deployed OpenSearch model, and uses the new
provider only if every pair reaches cosine 0.9999. So an install upgraded from v0.6.x keeps its ML
Commons model until the engine's vectors are accepted, then switches on its own; otherwise it
stays on `opensearch` and logs an error. A fresh install has no ML Commons model, so there is
nothing to compare and the engine is used from the first file. With text-embeddings-inference, run it with `--dtype float32`; the app truncates each text
to the same 128-token window OpenSearch embeds.

Embedding sees unredacted transcript text. A remote URL outside loopback, private (RFC1918),
link-local or a compose service name is refused unless `SEARCH_EMBEDDING_ALLOW_REMOTE_EGRESS=true`.

With `remote` you can serve more than one model and give each tenant its own, up to
`SEARCH_EMBEDDING_MAX_SPACES` (default 3) live vector spaces. How that works, how a tenant is moved
between models, and what is not measured yet are in
[Embedding spaces and model moves](../operations/embedding-spaces.md).

### Scaling to Large Indexes

For deployments with 10,000+ transcripts:

- **Model**: `all-MiniLM-L6-v2` (fast)
- **OpenSearch heap**: raise `OPENSEARCH_JAVA_OPTS` (4 GB is the default; never more than 50% of RAM)
- **Indexing**: see [Search and Indexing Tuning](./environment-variables.md#search-and-indexing-tuning) for `SEARCH_BULK_BATCH_SIZE`, `REINDEX_PARALLEL_WORKERS` and the retry/sweep settings

## Next Steps

- [Search & Filters User Guide](../user-guide/search-and-filters.md) - How users interact with search
- [Performance Optimization](../operations/performance-tuning.md) - Advanced tuning
- [Troubleshooting](../installation/troubleshooting.md) - General system issues

## Neural search internals

The operator procedure is in [Neural search setup](../configuration/neural-search-setup.md).

## HNSW Vector Indexing

The vector index uses HNSW (Hierarchical Navigable Small World) with these parameters:

| Parameter | Value | Purpose |
|-----------|-------|---------|
| `ef_construction` | 256 | Build-time quality (higher = more accurate index, slower build) |
| `m` | 16 | Number of bi-directional links per node (higher = better recall, more memory) |
| Similarity | Cosine | Distance metric for comparing embeddings |

These settings prioritize search recall over index build speed, which is appropriate because transcripts are indexed once (during post-processing) but searched many times. The index is also sorted by `file_uuid` + `chunk_index` to optimize the collapse-by-file grouping used in search results.

## Server-Side Embeddings via ML Commons

OpenTranscribe generates embeddings server-side within OpenSearch rather than in the backend application. Documents are sent as raw text through an OpenSearch ingest pipeline that automatically calls the deployed ML model to generate vector embeddings during indexing. This eliminates network round-trips for embedding generation, ensures consistency (one model version across all indexed documents), and keeps the embedding model out of the backend's memory footprint.

### API Endpoints

The search administration endpoints live under `/api/search` (`GET /models/neural`, `POST /models/neural/{name}/register`, `POST /models/neural/{name}/deploy`, `GET /models/neural/status`, `POST /reindex`, `POST /reindex/stop`, `GET /reindex/status`, `GET /index-health`, `POST /repair-indices`, `GET /degraded-embeddings`, `POST /reembed-degraded`). The search itself is `GET /api/search` with `search_mode=hybrid|keyword`. Interactive documentation is at `/api/docs` where `ENABLE_API_DOCS` allows it.
