---
title: "OpenSearch neural search setup"
description: "Set up neural (semantic) search in OpenTranscribe: the engine's embeddings, the embedding model catalog, choosing a model, reindexing, offline use and scaling."
---
![/settings > Data & Storage > Search & Indexing: Health, model chips, re-index and repair](/img/screenshots/settings/admin-search-indexing.png)

Neural search enables AI-powered semantic search capabilities in OpenTranscribe, allowing users to find transcripts based on meaning and context rather than just keywords.

## Overview

**What is Neural Search?**

Neural search uses machine learning embeddings to understand the semantic meaning of text. Instead of matching keywords, it finds conceptually similar content across transcripts.

**Examples:**
- Search for "financial reporting procedures" finds mentions of "quarterly earnings calls" and "budget reviews"
- Search for "meeting organizer" finds references to "facilitator", "moderator", "lead coordinator"
- Search for "action items" finds TODO discussions even if the word "action" isn't used

Neural search is combined with keyword search by rank fusion: see [Hybrid search and internals](./neural-search-hybrid.md). When something is wrong, see [Neural search troubleshooting](./neural-search-troubleshooting.md).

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
  [Performance Tuning](../operations/opensearch-tuning.md#opensearch-heap-what-it-is-actually-for).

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

## Embedding batch size

With the default provider the app sends text to the engine, at most `SEARCH_EMBEDDING_INFLIGHT` (default 2) calls at once per process, and writes the vectors. Chunks per bulk request are set by `SEARCH_BULK_BATCH_SIZE` (default 100). Under the legacy `opensearch` provider the model runs inside OpenSearch's ingest pipeline and `SEARCH_NEURAL_BATCH_SIZE` (default 5) sets the documents per embedding call; lower both if OpenSearch runs out of heap while indexing. They are listed in [Environment Variables](./environment-variables.md#search-and-indexing-tuning).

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

Files indexed while the neural backend was down have no vectors until you re-embed them: see [Recovering text-only files](./neural-search-troubleshooting.md#recovering-text-only-files-from-a-neural-search-outage).

The search page's Smart and Exact modes are described in [Search and filters](../user-guide/search-and-filters.md). Model selection is an administrator feature: the platform administrator under Settings, Data & Storage, Search & Indexing, and an organization administrator on the **Search model** card when that capability is on.

:::note[Several organizations]
Everything that rebuilds, repairs or reconfigures the search index for the whole deployment acts on every organization's data at once: **Reindex All Transcripts**, stopping a reindex, index repair, moving the personal scope to another embedding model, saving the allow-list, and registering, deploying or undeploying a neural model. On a deployment that hosts several organizations these need a super admin; any other administrator receives a 403 and nothing runs. A single-tenant deployment lets every administrator run them. Viewing status, index health and the model list is unchanged.

## Offline & Airgapped Setup

Search embeddings come from the engine, which loads its pinned models from the model cache: copy `models/` (from `scripts/ops/download-models.sh`) to the offline machine and set `MODEL_CACHE_DIR`. The full procedure is in [Offline Installation](../installation/offline-installation.md).

:::note[Upgraded installs and `SEARCH_EMBEDDING_PROVIDER=opensearch`]
An install upgraded from an earlier release keeps the ML Commons model its cluster already has, and serves queries from it until the engine's parity check accepts. Choosing `opensearch` adopts a model the cluster already has (or the one named by `OPENSEARCH_NEURAL_MODEL_ID` in managed mode); it never downloads or registers one. On a cluster with no model, neural search reports `degraded`.
:::

## Advanced Configuration

### Using Custom Models

Only the seven models listed under Available Models can be selected. A model that merely exists on Hugging Face fails registration in OpenSearch, so adding one needs code changes (the model catalog in the backend) and a verification run against a throwaway OpenSearch cluster, as described in the [Admin Panel guide](../user-guide/admin-search-and-data.md#embedding-model-selection).

### Computing Embeddings Outside OpenSearch

`SEARCH_EMBEDDING_PROVIDER` chooses where vectors are computed; the default `remote` with `SEARCH_EMBEDDING_REMOTE_URLS` blank is the engine's own `POST /v1/embeddings`. To use your own server (for example text-embeddings-inference, `./opentr.sh start dev --with-embeddings`), list its URLs in `SEARCH_EMBEDDING_REMOTE_URLS` and its key in `SEARCH_EMBEDDING_REMOTE_API_KEY`; the engine's secret is never sent to it. Run it with `--dtype float32`. Switching an existing index between `opensearch` and `remote` needs no re-embedding: at startup the app embeds a probe set with both and switches only if every pair reaches cosine 0.9999.

Embedding sees unredacted transcript text. A remote URL outside loopback, private (RFC1918), link-local or a compose service name is refused unless `SEARCH_EMBEDDING_ALLOW_REMOTE_EGRESS=true`. More than one model per tenant: [Embedding spaces and model moves](../operations/embedding-spaces.md).

### Scaling to Large Indexes

For deployments with 10,000+ transcripts:

- **Model**: `all-MiniLM-L6-v2` (fast)
- **OpenSearch heap**: raise `OPENSEARCH_JAVA_OPTS` (4 GB is the default; never more than 50% of RAM)
- **Indexing**: see [Search and Indexing Tuning](./environment-variables.md#search-and-indexing-tuning) for `SEARCH_BULK_BATCH_SIZE`, `REINDEX_PARALLEL_WORKERS` and the retry/sweep settings
