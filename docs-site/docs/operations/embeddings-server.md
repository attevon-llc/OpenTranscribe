---
title: TEI Embedding Server
description: Optional text-embeddings-inference sidecar for the remote search embedding provider
---

# TEI embedding server

By default search embeddings are computed inside OpenSearch (ML Commons). The `remote` provider
sends text to a separate embedding server instead. OpenTranscribe ships an optional compose overlay
for [Hugging Face text-embeddings-inference](https://huggingface.co/docs/text-embeddings-inference)
(TEI). **Nothing changes unless you start it**: the default provider stays `opensearch`.

## Start it

```bash
./opentr.sh start dev --with-embeddings        # CPU image, no GPU needed
./opentr.sh start dev --with-embeddings=gpu    # CUDA image (Ampere, sm_86)
```

The flag adds `docker-compose.embeddings.yml` (and `docker-compose.embeddings-gpu.yml` for `=gpu`)
and sets, on the backend and the indexing workers:

| Variable | Value |
|---|---|
| `SEARCH_EMBEDDING_PROVIDER` | `remote` |
| `SEARCH_EMBEDDING_REMOTE_URLS` | `http://text-embeddings:8080` |

From the host the server is on `http://localhost:5191` (loopback only). `GET /health` is 200 once
the model is loaded; `GET /info` reports the model.

`--fresh` stacks are isolated like every other `--with-*` overlay: the host ports take the port
offset and the services are re-pinned into the fresh project. `EMBEDDINGS_GPU_DEVICE_ID` is never
offset.

## What is pinned

- **Image by digest**, TEI v1.10.1: `cpu-1.10.1` and `86-1.10.1` (the `86` image targets compute
  capability 8.6, which covers the RTX 3080 Ti and RTX A6000). Bump the tag and digest together in
  both overlay files, and scan with Trivy before publishing.
- **Model by commit sha** (`SEARCH_EMBEDDING_MODEL_ID` plus `SEARCH_EMBEDDING_MODEL_REVISION`),
  default `sentence-transformers/all-MiniLM-L6-v2`, the model ML Commons serves today.
- `--dtype float32` (`EMBEDDINGS_DTYPE`), to match the ML Commons vectors. fp16 may fall below the
  parity floor. `--max-client-batch-size 32`, `--max-batch-tokens 16384`,
  `--max-concurrent-requests 64`.

## Resources and GPU

The container runs as `CONTAINER_UID_GID` (non-root), drops all capabilities, listens on 8080, and
is bounded to `EMBEDDINGS_CPUS` (default 4) and `EMBEDDINGS_MEM_LIMIT` (default 4g).

`=gpu` reserves one card, `EMBEDDINGS_GPU_DEVICE_ID` (default **1**, never 0; GPU 0 may run
unrelated work). `--gpu-device` does not move it. On a 12 GB card the CPU image is the steady-state
choice; use the GPU for bulk re-embedding. `=gpu` is refused when no NVIDIA container runtime is found.

## Models and offline use

The model cache is `${MODEL_CACHE_DIR}/huggingface`, the same cache the rest of the stack uses (TEI
reads its `hub/` directory). For an air-gapped host, pre-fetch the model while online, then set
`EMBEDDINGS_HF_OFFLINE=1` and `EMBEDDINGS_CACHE_MODE=ro`.

To run a second model beside the first during a model switch, set
`SEARCH_EMBEDDING_NEXT_MODEL_ID` / `SEARCH_EMBEDDING_NEXT_MODEL_REVISION`, start with
`COMPOSE_PROFILES=embeddings-switch` (port `EMBEDDINGS_NEXT_PORT`, default 5192), and add its URL to
`SEARCH_EMBEDDING_REMOTE_URLS`.

Design and rationale: `docs/design/v080_search_embeddings_plan.md`, section 2.7.
