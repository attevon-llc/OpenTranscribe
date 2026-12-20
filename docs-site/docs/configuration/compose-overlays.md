---
title: "Compose files and deployment overlays"
description: "Compose files and deployment overlays"
---

Part of [Docker Compose Installation](../installation/docker-compose.md).

## Docker Compose Structure

OpenTranscribe uses a base + override pattern. The main overlays:

### File Structure

```text
docker-compose.yml          # Base configuration (all environments)
deploy/compose/dev/docker-compose.dev.yml # Development overrides (loaded by opentr.sh; source checkout only)
deploy/compose/docker-compose.prod.yml     # Production overrides (Docker Hub images)
deploy/compose/docker-compose.gpu.yml      # NVIDIA GPU reservation
deploy/compose/docker-compose.lite.yml     # Lite (CPU-only, cloud ASR) images
deploy/compose/docker-compose.engine-gpu.yml # GPU reservation for the ot-engine service (loaded when an NVIDIA runtime is present)
deploy/compose/docker-compose.nginx.yml    # NGINX reverse proxy / HTTPS
deploy/compose/docker-compose.offline.yml  # Offline/airgapped overrides
deploy/compose/docker-compose.watch.yml    # Watch sources (see Watch Sources)
deploy/compose/services/docker-compose.monitoring.yml # Prometheus and Grafana
deploy/compose/docker-compose.gpu-scale.yml # Multi-GPU scaling overrides
deploy/compose/docker-compose.backup.yml   # Scheduled in-app backups
```

In a production install `./opentranscribe.sh` picks the overlays for you. `./opentr.sh` does the same for a source checkout.

### Usage

**Development** (with hot reload, from a source checkout):
```bash
./opentr.sh start dev
```

**Production** (with Docker Hub images):
```bash
./opentranscribe.sh start
```

**Offline** (airgapped environment): see [Offline Installation](../installation/offline-installation.md).

**Multi-GPU** (parallel processing): see [Multi-GPU Scaling](./multi-gpu-scaling.md). From a source checkout it is `./opentr.sh start dev --gpu-scale`.

`./opentr.sh` and `./opentranscribe.sh` build the compose file chain for you. Assembling it by hand with `docker compose -f ...` silently drops overlays (for example the GPU or engine-GPU ones), so only do that after checking `./opentranscribe.sh compose-files`.

Service Architecture: see [Ports, services and proxy routes](./ports-and-services.md).

## Deployment types and launch commands

This table is about launch commands and overlays. For what each image can do (local or cloud transcription, where speakers are detected, which cloud models return speakers), see [Deployment Variants](../installation/deployment-variants.md).

| Deployment | Command | Notes |
|---|---|---|
| **Dev (default)** | `./opentr.sh start dev` | Vite hot-reload, relaxed auth limits, loads `deploy/compose/dev/docker-compose.dev.yml`. |
| **Production** | `./opentranscribe.sh start` (checkout: `./opentr.sh start prod`) | Docker Hub images, nginx when `NGINX_SERVER_NAME` is set, strict auth. Add `--build` to `./opentr.sh start prod` to build the images from source and start with those instead. |
| **CPU-only** | `./opentr.sh start dev --cpu` | Full image, local transcription on CPU; skips the GPU overlay. Speaker detection is not switched off by this mode: when a user's speaker-detection choice puts it on this server, it runs on the CPU. To skip it, choose Off in Settings (the old `ENABLE_DIARIZATION` variable is gone; see [Environment Variables](./environment-variables.md)). |
| **Lite (cloud only)** | `./opentr.sh start dev --lite` | No GPU. Transcription and speaker detection are done by cloud providers you configure; lite has no local Whisper and no local speaker detection (choosing either is refused with a clear message, issue #1228). Voiceprints for cross-file speaker identification are still computed on this server's CPU, by the engine's CPU build; that is why the lite image still ships `pyannote.audio` and a CPU `torch`. Which image each variant uses and what it can run: [Deployment Variants](../installation/deployment-variants.md). |
| **GPU scale (dual-GPU)** | `./opentr.sh start dev --gpu-scale` | N parallel workers on `GPU_SCALE_DEVICE_ID`; keeps the default worker too when `GPU_SCALE_DEFAULT_WORKER=1`. |
| **Engine** | included in every `./opentr.sh start` | The Rust `ot-engine` service is the only processing path in every stack; there is no flag to turn it on or off and no fallback (a missing or unready engine fails jobs visibly). Provision its models with `./scripts/ops/download-models.sh`, check it with `./opentr.sh engine healthcheck --ready`. GPU, secret and models: [Engine](../operations/engine-preview.md). |
| **TEI embedding server** | `./opentr.sh start dev --with-embeddings[=<slots>]` | Optional [text-embeddings-inference](https://huggingface.co/docs/text-embeddings-inference) sidecar for the `remote` search embedding provider. One container per model slot (a, b, c). Sets `SEARCH_EMBEDDING_PROVIDER=remote` and `SEARCH_EMBEDDING_REMOTE_URLS` (one `http://text-embeddings-<slot>:8080` per slot) on the backend and indexing workers; without the flag nothing changes (default provider `remote`, embedding with the engine). CPU by default, with a RAM/VRAM budget check; `=a,b:gpu` puts a slot on the CUDA image (Ampere, sm_86) on `EMBEDDINGS_GPU_DEVICE_ID` (default 1, never 0; not moved by `--gpu-device`). Details: [TEI embedding server](../operations/embeddings-server.md). |
| **NAS / NVMe storage** | `./opentr.sh start dev --nas` | Bind-mounts custom host paths for media/DB/search. Auto-detected from `.env`; `--no-nas` suppresses it. |
| **Fresh / isolated** | `./opentr.sh start dev --fresh <name>` | Throwaway stack, own project + volumes, NAS overlay never loaded. See [Fresh Deployments](../operations/fresh-deployments.md). |
| **Monitoring** | `./opentr.sh start dev --with-monitoring` | Prometheus (:5186) + Grafana (:5185). See [Monitoring](../operations/monitoring.md). |
| **Watch sources** | `./opentr.sh start dev --with-watch` | Mounts `WATCH_HOST_PATH` for auto-import. |
| **In-app backups** | `./opentr.sh start dev --with-backup` | Mounts `BACKUP_HOST_PATH` for scheduled backups. See [Backup & Restore](../operations/backup-restore.md). On a production install, set `BACKUP_OVERLAY_ENABLED=true` in `.env` instead (`./opentranscribe.sh` has no `--with-*` flags) — commented out by default since it also recreates the OpenSearch container. |
| **LDAP test IdP** | `./opentr.sh start dev --with-ldap-test` | lldap at `localhost:6360` (LDAPS, test CA), UI `:17170`. |
| **Keycloak test IdP** | `./opentr.sh start dev --with-keycloak-test` | Keycloak at `localhost:8180`. |
| **Authentik test IdP** | `./opentr.sh start dev --with-authentik-test` | Authentik at `localhost:9022`. |
| **Mock LLM / mock cloud ASR** | `./opentr.sh start dev --with-mock-llm` / `--with-mock-asr` | OpenAI-compatible mock at `localhost:5199`; Gladia stand-in at `localhost:5198`. Chat, summaries and cloud ASR work with no GPU, API key or vendor account. |
| **SMB test share** | `./opentr.sh start dev --with-smb-test` | Samba share for watch-source testing. |
| **PKI / mTLS** | `./opentr.sh start prod --build --with-pki` | mTLS at `https://localhost:5182`. **Production mode only** (Vite can't do mTLS). `--build` is there so the checkout's own code is what runs; see [PKI authentication](../authentication/pki.md) for an installed deployment. |
| **Offline / air-gapped** | See `scripts/ops/install-offline-package.sh` | Pre-downloaded models, `HF_HUB_OFFLINE=1`, no network calls. |
| **Benchmark** | `./opentr.sh bench …` | Isolated `otbench-*` stack for performance measurement. |
| **AWS (managed OpenSearch + S3)** | `./opentranscribe.sh start` with `.env` set to [the AWS profile](./environment-variables.md#the-aws-profile) | No dedicated overlay/flag — SigV4 auth, a managed embedding model, native S3, and (on a multi-node domain) `OPENSEARCH_CHUNKS_INDEX_REPLICAS>0` are all plain env vars the existing seams already branch on. |

Flags combine where they make sense (e.g. `--gpu-scale --nas`,
`--with-monitoring --with-watch`). The dev file is loaded only because `opentr.sh`
names it: Compose does not load it by itself, so a hand-written chain must list it.

:::note[PKI in development]
The dev `--with-pki` flow uses `deploy/compose/dev/docker-compose.pki-dev.yml`, which only overrides
`frontend` + `backend` — every other service comes from the dev override, so the
override **must** be in the chain (`./opentr.sh` handles this). Because the dev
override already publishes Vite on `:5173` and the docs site on `:5183`, the PKI
nginx frontend's plain-HTTP port is published on a distinct host port
(`PKI_HTTP_PORT`, default `5187`); the mTLS entrypoint is `PKI_HTTPS_PORT`
(default `8443`).

Both PKI chains add `deploy/compose/services/docker-compose.pki-certs.yml`, the one file that mounts the three
certificate files, after the PKI overlay.
:::
