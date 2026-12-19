---
title: "Hybrid search and neural search internals"
description: "How OpenTranscribe merges keyword and neural search results with Reciprocal Rank Fusion, how scores are filtered, and the HNSW index parameters and search administration endpoints."
---

![/settings > Data & Storage > Search & Indexing: Health, model chips, re-index and repair](/img/screenshots/settings/admin-search-indexing.png)

Part of [OpenSearch neural search setup](./neural-search-setup.md).


:::tip[Hybrid Search]
OpenTranscribe combines BM25 full-text search with neural search using Reciprocal Rank Fusion (RRF). This gives you the speed of keyword search plus the intelligence of semantic search.
:::

## Hybrid search pipeline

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

## Fusion strategy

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

## How vectors are computed

By default the engine computes every vector: the backend sends each chunk's text to the engine's
`POST /v1/embeddings` while indexing, and the query's text at search time, and writes or searches
with the vectors itself, so no model runs in the backend or in OpenSearch. Under the legacy
`opensearch` provider, OpenSearch's ML Commons plugin serves the model and an ingest pipeline
generates each vector while indexing. Vectors are stored in an HNSW index; keyword and
semantic results are merged with Reciprocal Rank Fusion. The index parameters and the search
administration endpoints (under `/api/search`) are in
the sections below.

## HNSW vector indexing

The vector index uses HNSW (Hierarchical Navigable Small World) with these parameters:

| Parameter | Value | Purpose |
|-----------|-------|---------|
| `ef_construction` | 256 | Build-time quality (higher = more accurate index, slower build) |
| `m` | 16 | Number of bi-directional links per node (higher = better recall, more memory) |
| Similarity | Cosine | Distance metric for comparing embeddings |

These settings prioritize search recall over index build speed, which is appropriate because transcripts are indexed once (during post-processing) but searched many times. The index is also sorted by `file_uuid` + `chunk_index` to optimize the collapse-by-file grouping used in search results.

## API endpoints

The search administration endpoints live under `/api/search` (`GET /models/neural`, `POST /models/neural/{name}/register`, `POST /models/neural/{name}/deploy`, `POST /models/neural/{name}/undeploy`, `GET /models/neural/status`, `POST /reindex`, `POST /reindex/stop`, `GET /reindex/status`, `GET /index-health`, `POST /repair-indices`, `GET /degraded-embeddings`, `POST /reembed-degraded`). The search itself is `GET /api/search` with `search_mode=hybrid|keyword`. Interactive documentation is at `/api/docs` where `ENABLE_API_DOCS` allows it.
