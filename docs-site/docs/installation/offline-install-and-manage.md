---
title: "Installing and managing an offline installation"
description: "Install an OpenTranscribe offline package on an air-gapped Linux server, configure it, run a local LLM, manage the stack with opentr.sh, back up, update and replace models."
---

Part of [Offline / airgapped installation](./offline-installation.md). The package comes from [Building the offline package](./offline-building-package.md). Problems and removal: [Troubleshooting and uninstalling](./offline-troubleshooting.md).

## Before you install

On the target machine you need Ubuntu or Debian (the installer warns on others), Docker and Docker Compose v2, root or sudo access, and 80 GB free disk (the installer refuses to continue below that). For a GPU also install the NVIDIA driver and the NVIDIA Container Toolkit, and check them:

```bash
nvidia-smi
docker run --rm --gpus all nvidia/cuda:12.8.0-base-ubuntu22.04 nvidia-smi
```

The CUDA test image must already be on the machine; otherwise run `nvidia-smi` through any image you loaded. Without a GPU the installer falls back to CPU mode. Hardware figures are in [Hardware requirements](./hardware-requirements.md).

## Install

```bash
tar -xf opentranscribe-offline-v*.tar.xz     # skip for an uncompressed directory
cd opentranscribe-offline-v*/
sudo ./install.sh
```

The installer, in order:

1. Validates Docker, Compose, GPU and disk space.
2. Verifies the package against `checksums.sha256`.
3. Loads the Docker images (15-30 minutes).
4. Copies the files to `/opt/opentranscribe/` (the wrapper becomes `opentr.sh`, plus `uninstall.sh`).
5. Copies the models and sets their owner to `1000:999`, the user the containers run as (10-20 minutes). It also creates the folders the containers write, such as `models/opensearch-synonyms`.
6. Creates `/opt/opentranscribe/.env` from `.env.example` with generated secrets and detected GPU settings, and creates the engine's internal secret when it is missing. `HF_HUB_OFFLINE=1` comes from `docker-compose.offline.yml`, not `.env`. `.env` is mode 600 and owned by root; the engine secret is mode 600 and owned by `1000:999`, and everything else is owned by root.

The whole run takes 30-60 minutes. Then review `.env` and start the stack. No Hugging Face token is needed: the models are pre-installed and ungated.

```bash
sudo nano /opt/opentranscribe/.env
cd /opt/opentranscribe && sudo ./opentr.sh start
```

Check it with `sudo ./opentr.sh status` and `sudo ./opentr.sh logs backend`, then upload a test file in the web UI.

## What offline mode changes

`deploy/compose/docker-compose.offline.yml` makes the stack run from what is already on the machine:

- `pull_policy: never` on every service, so only pre-loaded images are used
- `HF_HUB_OFFLINE=1` on the model-using workers, so a missing model fails fast instead of waiting on the network
- Models are read from `MODEL_CACHE_DIR` (`huggingface`, `nltk_data`, `engine`)

It does not block outbound traffic. Features that need the internet (media URL downloads, cloud ASR, cloud LLM providers) fail without a connection.

## A local LLM for AI features

Summaries and chat need an LLM you host yourself. Run vLLM or Ollama on the machine or the LAN with a model you copied in advance (for Ollama, pull the model on an internet machine and copy it over), then add it under Settings > AI & Chat > LLM Provider Configuration. A `.env` fallback also works:

```bash
LLM_PROVIDER=vllm  # or ollama
VLLM_BASE_URL=http://your-server:8000/v1
```

Endpoints on a private network need `LLM_ALLOW_PRIVATE_ENDPOINTS=true`. More in [Self-hosted LLM](../operations/self-hosted-llm.md).

## Managing the installation

The wrapper is `/opt/opentranscribe/opentr.sh` and runs with sudo:

```bash
sudo ./opentr.sh start [--gpu-scale]    # --gpu-scale: one engine per card on a multi-GPU host
sudo ./opentr.sh stop
sudo ./opentr.sh restart [--gpu-scale]
sudo ./opentr.sh status
sudo ./opentr.sh logs [service]         # e.g. backend, celery-worker, ot-engine
sudo ./opentr.sh restart-backend        # or restart-frontend
sudo ./opentr.sh shell [service]
sudo ./opentr.sh health                 # per-service health
sudo ./opentr.sh backup                 # database dump into /opt/opentranscribe/backups/
sudo ./opentr.sh clean                  # DESTRUCTIVE: down -v, removes containers and volumes (the database); the model cache is kept
```

The engine is ready once its models verify; watch `sudo ./opentr.sh logs ot-engine` after a start. If it never becomes ready, jobs fail visibly rather than falling back.

## Backups

```bash
sudo ./opentr.sh backup
```

To restore a dump, start the stack and feed it to Postgres:

```bash
cd /opt/opentranscribe
sudo ./opentr.sh start
sudo docker compose -f docker-compose.yml -f deploy/compose/docker-compose.offline.yml exec -T postgres psql -U postgres -d opentranscribe < backups/backup_file.sql
```

## Updating

An update is a new package: build it on the internet machine, transfer it, then on the air-gapped machine:

1. `sudo ./opentr.sh stop`
2. `sudo ./opentr.sh backup`
3. Extract the new package and run its `sudo ./install.sh`.
4. Restore the dump only if the data is missing.

To replace only the models, stop the services, replace `/opt/opentranscribe/models/` with the `models/` directory of the new package (the engine's sets are pinned by sha256 in its manifest, so loose files from elsewhere fail verification), then start again and watch the engine log.

Free disk space with `docker system df`; `docker system prune -a` removes every image not in use, so run it only when you can reload the package.
