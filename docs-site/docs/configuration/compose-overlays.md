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
