---
title: Deployment Configuration
description: Every deployment type and its launch command, the first-init healthcheck model, the cross-worker scratch contract, GPU modes and the storage overlay
---

OpenTranscribe ships as a base `docker-compose.yml` plus a set of **overlay**
files that are layered on for each deployment scenario. The scripts compose the correct overlay
set for you, so **always launch the stack through them** rather than bare `docker compose`:
containers then get the right database, storage, network, and environment.

:::tip[Which script?]
An installed deployment uses `./opentranscribe.sh`. It picks the overlays itself (GPU, CPU-only,
lite, NGINX, backup) from your `.env` and the files next to the base compose file, and
`./opentranscribe.sh compose-files` prints the chain it chose. The `--with-*`, `--nas`, `--fresh`
and other flags in the table below belong to `./opentr.sh`, the script of a git checkout; the
**Notes** column says what to set in `.env` for the installed equivalent where there is one.

Bare `docker compose up` skips the overlays and can attach to a differently-configured stack:
symptoms include schema errors, wrong storage, or workers that silently re-download every file.
See [Fresh & Isolated Deployments](./fresh-deployments.md) for safe experimentation.
:::

The Deployment types and launch commands reference is on [Compose files and deployment overlays](../configuration/compose-overlays.md#deployment-types-and-launch-commands).

## First-init healthcheck model (why it matters)

On a **fresh start against a large or bind-mounted data directory**, the
datastores need time to initialize — PostgreSQL creates the cluster and WAL,
MinIO reconciles buckets/IAM (the real media volume can be hundreds of GB), and
OpenSearch boots the JVM and recovers shards. The application tier
(`backend`, workers) starts only after these are healthy, via Docker Compose
`depends_on: { condition: service_healthy }`.

The failure this prevents: if a datastore's first init takes longer than the
healthcheck's `retries × interval` window, Compose marks it **unhealthy** and
**aborts every service that depends on it** — leaving containers stuck in the
`Created` state, or the backend running migrations against a half-built schema
("relation does not exist").

The base compose therefore gives each datastore a healthcheck **`start_period`**
(a grace window during which failing probes don't count against the retry
budget):

| Service | `start_period` | Reason |
|---|---|---|
| `postgres` | 60 s | Cluster create + WAL setup on a fresh bind mount. |
| `minio` | 60 s | First-boot bucket/IAM reconciliation on a large data dir. |
| `opensearch` | 60 s | JVM boot + shard recovery on a large existing index. |
| GPU / CPU / embedding / model workers | 120 s | Cold model preload + first-run HuggingFace download. |

`redis` uses a tight healthcheck (5 s timeout, 10 retries). The one-shot `migrate`
service waits on `postgres: service_healthy`, applies the migrations and exits; `backend`
and every Celery worker wait on `migrate: service_completed_successfully`, and every
worker also waits on `backend: service_healthy`, so nothing can race the schema before
migrations have applied. `migrate` exiting `0` is its success state; `./opentr.sh start`
does not report it as a stopped service.

`./opentr.sh start` and `reset` launch with **`up -d --wait --wait-timeout 700`**:
the command blocks until every service is healthy (the timeout covers the
backend's start window). A container that is created but never becomes healthy now
surfaces as a non-zero exit with a service-status table and recent logs, instead
of an optimistic "starting up" message.

## The `pipeline_scratch` cross-worker handoff

Transcription is a two-stage pipeline: a CPU worker preprocesses the source media
into a 16 kHz WAV, and a GPU worker consumes that WAV for transcription +
diarization. To avoid re-downloading the (much larger) source from MinIO on the
GPU side, same-host workers hand the WAV off through a **shared named volume**,
`pipeline_scratch`, mounted at `/scratch/opentranscribe`:

- The CPU worker stages the preprocessed WAV into the scratch volume (atomic
  rename + hard-link).
- The GPU worker reads it directly from the same volume.
- A MinIO fallback covers the multi-host case (different physical hosts can't
  share the volume).

**The contract:** every worker that participates in transcription **must mount
`pipeline_scratch:/scratch/opentranscribe`**. If a worker is missing the mount it
can't see the staged WAV and silently falls back to re-downloading each file from
MinIO — correct, but much slower. This mount is now present on the default GPU
worker and the scaled GPU worker across the dev, prod,
and offline overlays.

### Multi-node deployments: turn the handoff off

When the CPU and GPU workers run on different hosts (separate nodes in an orchestrator), no
directory can be shared between them, so the handoff can only fail: on a read-only root
filesystem the write fails for every file, and on a writable one the WAV lands in a directory
nothing on that host ever cleans up while the GPU worker reports the path as missing. Turn it
off so both sides go straight to object storage:

```bash
PIPELINE_SCRATCH_SHARED=false        # workers do not share a filesystem
ENGINE_SHARED_VOLUME_ENABLED=false   # optional: unset, it follows PIPELINE_SCRATCH_SHARED
```

| `ENGINE_SHARED_VOLUME_ENABLED` | `PIPELINE_SCRATCH_SHARED` | Engine WAV handoff |
|---|---|---|
| unset | unset / `true` | on (default) |
| unset | `false` | off |
| `false` | any | off |
| `true` | any | on |

With the handoff off, preprocessing writes nothing to `ENGINE_SHARED_VOLUME_PATH`, logs one
INFO line per worker process saying so, and the GPU task downloads the WAV from object storage
without logging a fallback warning.

:::warning[Scratch volume permissions]
The `pipeline_scratch` volume is root-owned when first created, but workers run as
UID 1000. `./opentr.sh` chowns it to `1000:999` (the container `appuser`) on startup; if you create the
stack by other means, the handoff will fall back to MinIO until the volume is
writable by the worker user.
:::

## GPU modes

OpenTranscribe supports three GPU topologies. All device IDs below are **host**
GPU indices (as seen by `nvidia-smi`).

### Single GPU (default)

One GPU runs both transcription and diarization. Set `GPU_DEVICE_ID` to the card
to use:

```bash
GPU_DEVICE_ID=0
./opentr.sh start dev
```

### Dual GPU (scale + keep default worker)

Run N parallel workers on a dedicated GPU **and** keep the default worker on its
own GPU, so **both cards do transcription**:

```bash
# GPU_SCALE_ENABLED does not enable scaling -- the --gpu-scale CLI flag does (see multi-gpu-scaling.md)
GPU_DEVICE_ID=0            # default worker runs here
GPU_SCALE_DEVICE_ID=2     # N parallel scaled workers run here
GPU_SCALE_WORKERS=4
GPU_SCALE_DEFAULT_WORKER=1 # 1 = keep the default worker too (dual-GPU); 0 = scaled only
./opentr.sh start dev --gpu-scale
```

`GPU_SCALE_DEFAULT_WORKER=1` is the dual-GPU toggle: it keeps the default worker
on `GPU_DEVICE_ID` alongside the scaled workers on `GPU_SCALE_DEVICE_ID`. Set it
to `0` to dedicate the default GPU to other work.

## Security posture

The compose files bind infrastructure ports to loopback, set `no-new-privileges`, and the installers
generate strong random secrets. What is exposed, how to widen it, and the full checklist are in
[Production deployment](./production-deployment.md#restricting-exposed-ports) and
[Security Hardening](./security-hardening.md).

## Storage overlay (NAS / NVMe)

By default all primary data lives in **Docker named volumes**. The optional
NAS/NVMe overlay (`deploy/compose/docker-compose.nas.yml`) instead **bind-mounts** custom host
paths for media (MinIO), the database (PostgreSQL), and the search index
(OpenSearch), configured in `.env`:

```bash
MINIO_NAS_PATH=/mnt/nas/opentranscribe/media
POSTGRES_DATA_PATH=/mnt/nvme/opentranscribe/postgres
OPENSEARCH_DATA_PATH=/mnt/nvme/opentranscribe/opensearch
```

The overlay is **auto-loaded** when any of those paths is set (with a banner);
`--no-nas` suppresses it (use named volumes; live bind data untouched) and
`--nas` opts in explicitly. The schema is built by the `migrate` step on start, not by a SQL file
mounted into the database, so a large bind mount does not slow the first boot.

:::warning[Protect live data]
Every NAS-overlay start writes a `.opentranscribe-live-data` marker into each
bind-mounted directory. Run `./opentr.sh data-paths` to see exactly which host
paths hold live data **before** deleting or cleaning up anything. Use
[`--fresh`](./fresh-deployments.md) for any experimental stack so it can never
touch this data.
:::
