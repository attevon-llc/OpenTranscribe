---
title: "Offline installation: troubleshooting and uninstalling"
description: "Fix common problems on an air-gapped OpenTranscribe install (services, GPU, engine, memory, database, ports) and uninstall it with the script or by hand."
---

Part of [Offline / airgapped installation](./offline-installation.md). Commands run from `/opt/opentranscribe` with sudo. The wrapper commands are in [Installing and managing](./offline-install-and-manage.md).

## Services will not start

```bash
sudo systemctl status docker        # start it if stopped
sudo ./opentr.sh logs
sudo ./opentr.sh health
```

## GPU not detected

```bash
nvidia-smi
docker run --rm --gpus all nvidia/cuda:12.8.0-base-ubuntu22.04 nvidia-smi
grep FORCE_CPU_MODE /opt/opentranscribe/.env     # should be false to use the GPU
```

If the toolkit works but the engine still runs on the CPU, set `FORCE_CPU_MODE=false` in `.env` and run `sudo ./opentr.sh restart`. The driver must be version 570 or newer; the engine image bundles its CUDA libraries, so no host CUDA toolkit is needed.

## Transcription fails

The engine must be ready, which needs its verified models in `/opt/opentranscribe/models/engine`:

```bash
sudo ./opentr.sh logs ot-engine
sudo ./opentr.sh logs celery-worker
```

If the engine reports missing or unverified models, the package was built without them or the directory was altered; copy the models again from the package. Task progress is on the Flower dashboard at http://localhost:5175/flower.

## Out of memory

The engine leases VRAM to each model from one budget, evicts idle models and refuses a job that cannot fit, with the reason in the file's error (read it in `sudo ./opentr.sh logs ot-engine`). A card too small for Whisper is refused for transcription. Set `FORCE_CPU_MODE=true` in `.env` to run on the CPU instead, then `sudo ./opentr.sh restart-backend`. CPU transcription is far slower than GPU. Precision and batch size are chosen by the engine from the card; there is nothing to tune in `.env`. Watch usage with `docker stats`.

## Database

```bash
sudo ./opentr.sh logs postgres
sudo ./opentr.sh shell postgres     # then: psql -U postgres -d opentranscribe
```

## Port conflicts

Edit `/opt/opentranscribe/.env`, then restart:

```bash
FRONTEND_PORT=8080     # default 5173
BACKEND_PORT=8081      # default 5174
FLOWER_PORT=8082       # default 5175
```

```bash
sudo ./opentr.sh restart
```

## Uninstalling

### With the script (recommended)

```bash
cd /opt/opentranscribe
sudo ./uninstall.sh
```

It asks for a typed `yes` first, then separately offers a database backup, removal of volumes (`docker compose down -v`), removal of images and a Docker system cleanup. It ends with `rm -rf /opt/opentranscribe`, models included. This is destructive.

### By hand

List the images first, while the directory still exists:

```bash
cd /opt/opentranscribe
docker compose -f docker-compose.yml -f deploy/compose/docker-compose.offline.yml config --images
sudo ./opentr.sh stop
sudo docker compose -f docker-compose.yml -f deploy/compose/docker-compose.offline.yml down -v
sudo rm -rf /opt/opentranscribe
```

Then `docker rmi` each listed image, and optionally `docker system prune -a` and `docker volume prune`.
