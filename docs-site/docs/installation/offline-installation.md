---
title: "Offline / airgapped installation"
description: "Run OpenTranscribe with no internet access: what works offline, what the offline package contains, system requirements and where to find the build, install, troubleshooting and Windows pages."
---

OpenTranscribe supports complete offline deployment for airgapped environments, secure facilities and locations with limited internet access.

## What works offline

- Transcription works fully offline.
- Speaker detection and embeddings work offline, but **only if the engine models were included in the package you built**. The engine cannot fetch its models air-gapped (see [Including the engine](#including-the-engine)).
- All AI models are cached locally, **when fetched with `scripts/ops/download-models.sh`**. Assembling the cache by hand omits the NLTK corpora (see the warning below).
- No external API calls are made.
- Not supported: media URL downloads (YouTube and similar), cloud ASR providers and cloud LLM providers (use a local LLM instead), and automatic model updates.

## The route

The maintained route is the packaged one. On an internet-connected checkout of the repository:

```bash
./scripts/build/build-offline-package.sh            # add --local to package locally built images
```

It pulls the images, provisions the models with `scripts/ops/download-models.sh`, and writes `offline-package-build/linux/opentranscribe-offline-v<version>.tar.xz` with a `.sha256` file (the package is tens of GB). On the air-gapped machine, extract it and run `sudo ./install.sh`: the installer loads the images, installs to `/opt/opentranscribe/` and copies the models. Then edit `/opt/opentranscribe/.env` and manage the stack with `sudo ./opentr.sh start` from `/opt/opentranscribe/`.

| Step | Page |
|------|------|
| Build the package on a machine with internet | [Building the offline package](./offline-building-package.md) |
| Install it, configure a local LLM, manage, back up and update | [Installing and managing an offline installation](./offline-install-and-manage.md) |
| Fix problems or uninstall | [Troubleshooting and uninstalling](./offline-troubleshooting.md) |
| Install on Windows with Docker Desktop | [Windows installer package](./offline-windows-installer.md) |

## What the package contains

- The Docker images the stack needs. The list comes from your compose files, so it never goes stale: on the build machine run `docker compose -f docker-compose.yml config --images` (the object-store image is a digest-pinned Silo image; see [Object Storage](../operations/object-storage.md)).
- The AI models, fetched with `./scripts/ops/download-models.sh ./models`: the engine's pinned sets (transcription, speaker detection, embeddings, reranking, redaction; no Hugging Face token needed) and the NLTK corpora. Search embeddings come from the engine's pinned model set, so no OpenSearch neural model is downloaded.
- The compose files, `.env.example`, helper scripts and `deploy/compose/docker-compose.offline.yml`.

:::warning[Do not assemble the model cache by hand]
Fetching only the engine's weights yourself **omits `punkt_tab`**, the sentence-boundary data the engine's sentence splitter loads at runtime. Without it transcripts are chunked by a regex fallback. Run `./scripts/ops/download-models.sh` instead: it does both.
:::

### Including the engine

The Rust engine (`ot-engine`) is the only processing path; there is no fallback to another engine. It needs its image and its pinned models on the machine:

- The offline compose file names the image `davidamacey/opentranscribe-engine:latest` with `pull_policy: never`, so the package must carry that image like the other images.
- The models live in `models/engine` (mounted at `/models/engine`). `./scripts/ops/download-models.sh` pulls, exports and verifies every set on the build machine and writes `engine-provision.json`; the builder copies the directory into the package. Without it the engine never becomes ready and jobs fail visibly.
- The engine's internal secret (`./secrets/ot_engine_internal_secret`) is created by the offline installer when it is missing; it is never printed or packaged.

## System requirements

**Build machine (internet-connected):** Ubuntu 20.04 or similar Linux, Docker 20.10+, Docker Compose v2+, 100 GB free disk and a fast connection.

**Target machine (air-gapped):**

- Ubuntu 20.04+ (recommended) or a compatible Linux distribution, Docker 20.10+ and Docker Compose v2+
- An NVIDIA GPU with at least 8 GB VRAM (16 GB or more recommended), NVIDIA driver 570 or newer and the NVIDIA Container Toolkit. The engine image bundles its CUDA runtime libraries, so no host CUDA toolkit is needed.
- 80 GB free disk, 16 GB RAM (32 GB recommended) and 4 or more CPU cores

Without a GPU the engine runs Whisper on the CPU, which is far slower. Per-card figures are in [Hardware requirements](./hardware-requirements.md).

## Limitations

- No media URL downloads, cloud LLM providers or cloud ASR providers.
- Models do not update themselves: ship new ones in a new package.
- The engine models cannot be provisioned, or re-provisioned, on the air-gapped machine. Build the package with `./scripts/ops/download-models.sh` so `models/engine/` ships already verified.

## Next steps

- [Docker Compose installation](./docker-compose.md)
- [LLM integration](../features/llm-integration.md)
