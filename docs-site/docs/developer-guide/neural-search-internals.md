---
title: Neural search internals
description: HNSW index parameters, server-side embeddings and the search administration endpoints
---

# Neural search internals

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

The search administration endpoints live under `/api/search` (`GET /models/neural`, `POST /models/neural/{name}/register`, `POST /models/neural/{name}/deploy`, `PUT /models/neural/active`, `GET /models/neural/status`, `POST /reindex`, `POST /reindex/stop`, `GET /reindex/status`, `GET /index-health`, `POST /repair-indices`, `GET /degraded-embeddings`, `POST /reembed-degraded`). The search itself is `GET /api/search` with `search_mode=hybrid|keyword`. Interactive documentation is at `/api/docs` where `ENABLE_API_DOCS` allows it.
