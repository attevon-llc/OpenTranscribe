---
title: "TEI embedding server"
description: Optional text-embeddings-inference sidecar for the remote search embedding provider
sidebar_label: "TEI Embedding Server"
---
![/settings > Data & Storage > Search & Indexing: Served models and Spaces panels](/img/screenshots/settings/settings-search-spaces.png)

By default (`SEARCH_EMBEDDING_PROVIDER=remote`) search embeddings are computed by the engine's own
`/v1/embeddings`; the legacy `opensearch` provider computes them inside OpenSearch (ML Commons). With
`SEARCH_EMBEDDING_REMOTE_URLS` set, the `remote` provider sends text to separate embedding servers
instead. OpenTranscribe ships an optional compose overlay
for [Hugging Face text-embeddings-inference](https://huggingface.co/docs/text-embeddings-inference)
(TEI). **Nothing changes unless you start it**: the default provider stays `remote` and embeds with the engine.

## Start it

```bash
./opentr.sh start dev --with-embeddings            # slot a on CPU, no GPU needed
./opentr.sh start dev --with-embeddings=a,b        # two models, one container each, both CPU
./opentr.sh start dev --with-embeddings=a,b:gpu    # slot b on the CUDA image (Ampere, sm_86)
./opentr.sh start dev --with-embeddings=gpu        # shorthand for a:gpu
```

TEI serves one model per process, so each served model is its own container,
`text-embeddings-<slot>`, with slot `a`, `b` or `c`. The flag adds `deploy/compose/services/docker-compose.embeddings.yml`
(plus `docker-compose.embeddings-gpu-<slot>.yml` for each GPU slot) and sets, on the backend and
the indexing workers:

| Variable | Value |
|---|---|
| `SEARCH_EMBEDDING_PROVIDER` | `remote` |
| `SEARCH_EMBEDDING_REMOTE_URLS` | one `http://text-embeddings-<slot>:8080` per enabled slot (unless you set it) |

From the host the servers are on `http://localhost:5191` (a), `5192` (b), `5193` (c), loopback only (`EMBEDDINGS_<S>_PORT`). `GET /health` is 200 once
the model is loaded; `GET /info` reports the model.

`--fresh` stacks are isolated like every other `--with-*` overlay: the host ports take the port
offset and the services are re-pinned into the fresh project. `EMBEDDINGS_GPU_DEVICE_ID` is never
offset.

## What is pinned

- **Image by digest**, TEI v1.10.1: `cpu-1.10.1` and `86-1.10.1` (the `86` image targets compute
  capability 8.6, which covers the RTX 3080 Ti and RTX A6000). Bump the tag and digest together in
  both overlay files, and scan with Trivy before publishing.
- **Model by commit sha** per slot (`EMBEDDINGS_<S>_MODEL_ID` plus `EMBEDDINGS_<S>_REVISION`, a
  40-hex sha that `opentr.sh` enforces). Defaults: slot a `sentence-transformers/all-MiniLM-L6-v2`
  (the model ML Commons serves today), slot b `paraphrase-multilingual-MiniLM-L12-v2`; slot c has
  no default and must be named.
- `--dtype float32` (`EMBEDDINGS_<S>_DTYPE`), to match the ML Commons vectors. fp16 may fall below the
  parity floor. `--max-client-batch-size 32`, `--max-batch-tokens 16384`,
  `--max-concurrent-requests 64`.

## Resources, budget and GPU

Each container runs as `CONTAINER_UID_GID` (non-root), drops all capabilities, listens on 8080, and
is bounded to `EMBEDDINGS_CPUS` (default 2) and a per-slot memory limit derived from the budget
below. `--tokenization-workers` is set (`EMBEDDINGS_TOKENIZATION_WORKERS`, default 2) because TEI
otherwise starts one tokenizer worker per CPU core, which several containers on one host would
oversubscribe ([CLI arguments](https://huggingface.co/docs/text-embeddings-inference/cli_arguments)).

**Budget check.** Before anything starts, `opentr.sh` sums the slots and refuses the run when over:

| Placement | Sum | Budget variable (default) |
|---|---|---|
| CPU slots | `EMBEDDINGS_<S>_RAM_MB` (1024) + 256 MB overhead each | `EMBEDDINGS_RAM_BUDGET_MB` (4096) |
| GPU slots | `EMBEDDINGS_<S>_VRAM_MB` (800) + 400 MB CUDA context each | `EMBEDDINGS_GPU_BUDGET_MB` (1200) |

The per-slot figures are estimates until the model matrix measures them. The GPU budget must equal
the engine profile's `gpu.reserved_external_mb` for the same card; with the default, one GPU slot
fits beside the engine on a 12 GB card and two do not.

A GPU slot reserves one card, `EMBEDDINGS_GPU_DEVICE_ID` (default **1**; `0` is refused, because
GPU 0 may run unrelated work). `--gpu-device` does not move it. Several TEI instances may share one
GPU ([TEI discussion 92](https://github.com/huggingface/text-embeddings-inference/discussions/92)),
but on a 12 GB card CPU slots are the steady-state choice; use the GPU for bulk re-embedding. A GPU
slot is refused when no NVIDIA container runtime is found.

## Models and offline use

The model cache is `${MODEL_CACHE_DIR}/huggingface`, the same cache the rest of the stack uses (TEI
reads its `hub/` directory). For an air-gapped host, pre-fetch each slot's model while online, then
set `EMBEDDINGS_HF_OFFLINE=1` and `EMBEDDINGS_CACHE_MODE=ro`.

Running a second model beside the first (a model switch) is just enabling another slot:
`--with-embeddings=a,b`.

Design and rationale: the search and embeddings design notes.
