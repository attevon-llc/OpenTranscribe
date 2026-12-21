---
title: Docker Compose Installation
---

This guide covers installing OpenTranscribe using Docker Compose - the recommended method for all deployment scenarios.

## Quick Installation

The fastest way to install OpenTranscribe is using our one-line installer:

```bash
curl -fsSL https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/master/setup-opentranscribe.sh | bash
```

Skip to [Manual Installation](#manual-installation) if you prefer more control.

:::tip[Choose a variant first]
The installer sets up the **full** image by default (local transcription and speaker detection, using a GPU when it finds one). Pass `--cpu` to run the full image on CPU only, or `--lite` for the **lite** image, which has no local transcription or local speaker detection and uses cloud providers for both. [Deployment Variants](./deployment-variants.md) explains the differences and gives the exact commands.
:::

## Prerequisites

### Required Software

**Docker Engine** and **Docker Compose v2** (`docker --version`, `docker compose version`).

:::warning[Important]
Use `docker compose` (with space), not `docker-compose`. Compose V2 is required.
:::

**Installing Docker:**
- **Linux**: [docs.docker.com/engine/install](https://docs.docker.com/engine/install/)
- **macOS**: [Docker Desktop for Mac](https://docs.docker.com/desktop/install/mac-install/)
- **Windows**: [Docker Desktop for Windows](https://docs.docker.com/desktop/install/windows-install/) with WSL2; see [Install on Windows with WSL 2](./windows-wsl.md)

### System Requirements

RAM, CPU and disk depend on the variant; see [Hardware Requirements](./hardware-requirements.md).

### Optional: NVIDIA GPU

For GPU acceleration with the full image (recommended; the lite image never uses a GPU):

1. An **NVIDIA GPU** (6GB+ VRAM; see [GPU Setup](./gpu-setup.md))
2. A current **NVIDIA driver** and the **NVIDIA Container Toolkit**

## Manual Installation

If you prefer manual installation or need more control:

### Step 1: Source checkout (development only)

Developing from source? Follow [Contributing](../developer-guide/contributing.md) and start with `./opentr.sh start dev`. Everything below is for an installed deployment.

### Step 2: Download Production Files (Deployment)

For **production deployment with Docker Hub images**, keep the base file and the production overlay under their own names. `deploy/compose/docker-compose.prod.yml` only adds image names and volumes on top of the service definitions in `docker-compose.yml`, so it cannot be renamed over the base file:

```bash
# Create directory
mkdir opentranscribe && cd opentranscribe

# Download the base file, the production overlay, the management script and the env template
BASE=https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/master
for f in docker-compose.yml deploy/compose/docker-compose.prod.yml opentranscribe.sh .env.example; do
  curl -fsSLO "$BASE/$f"
done
chmod +x opentranscribe.sh
```

`opentranscribe.sh` also layers optional overlays (GPU, lite, engine GPU, NGINX, backup) when it finds them next to the base file, along with the helper scripts under `scripts/`. The full file list is `release-manifest.txt` in the repository; the one-line installer downloads all of it, which is why it is the recommended route.

### Step 3: Configure Environment

```bash
# Copy environment template
cp .env.example .env

# Edit configuration
nano .env  # or use your preferred editor
```

**Key variables to configure:**

```bash
# Security (REQUIRED - replace every CHANGE_ME in .env.example; the installer
# generates these for you). Production refuses to boot on a placeholder
# JWT_SECRET_KEY or an unset REDIS_PASSWORD.
JWT_SECRET_KEY=your-jwt-secret-key
ENCRYPTION_KEY=your-encryption-key     # decrypts DB-stored secrets: never change after first use
REDIS_PASSWORD=strong-redis-password
OPENSEARCH_PASSWORD=strong-opensearch-password
FLOWER_PASSWORD=strong-flower-password
MINIO_KMS_SECRET_KEY=opentranscribe-key:<base64-32-bytes>   # encryption at rest; generate with: echo "opentranscribe-key:$(openssl rand -base64 32)"

# MINIO_KMS_SECRET_KEY is a single static key: the evaluation default. MinIO documents it as
# not for production, and it cannot be rotated. See operations/object-storage for the production options.

# Generate secrets with
openssl rand -hex 32

# Database (use strong passwords in production)
POSTGRES_PASSWORD=strong-password-here

# Storage
MINIO_ROOT_USER=minioadmin
MINIO_ROOT_PASSWORD=strong-minio-password

# GPU Settings (auto-detected by the installer; FORCE_CPU_MODE=true forces CPU)
WHISPER_MODEL=large-v3-turbo  # see .env.example for the supported values

# Model Cache (where AI models are stored)
MODEL_CACHE_DIR=./models
```

See [Environment Variables](../configuration/environment-variables.md) for all options.

**Optional:** LDAP, OIDC and PKI sign-in are configured in `.env`; see [Authentication Overview](../authentication/overview.md).

### Step 4: Download AI Models (Optional but Recommended)

Pre-download models to avoid first-use delays:

```bash
./opentranscribe.sh download-models     # production install
bash scripts/ops/download-models.sh         # source checkout
```

Either fetches the whole set: the engine's pinned model sets (several GB, ungated: no Hugging Face account or token) and the NLTK corpora. On a GPU deployment that includes the [NVIDIA streaming models](../features/local-transcription-models.md#the-streaming-models-are-installed-by-default), whose licences are accepted for you; `--no-streaming-models` leaves them out. See [Hardware Requirements](./hardware-requirements.md#model-cache) and, for airgapped hosts, [Offline Installation](./offline-installation.md).

### Step 5: Start OpenTranscribe

**For development (source checkout only):**
```bash
./opentr.sh start dev
```

**For an installed deployment (Docker Hub images):**
```bash
./opentranscribe.sh start
```

Use the script rather than a bare `docker compose up -d`: it assembles the right chain of compose files (base, production overlay, then GPU, lite, engine GPU, NGINX and backup overlays as they apply). `./opentranscribe.sh compose-files` prints the chain it chose.

### Step 6: Verify Installation

Check that all services are running:

```bash
# Check service status
./opentranscribe.sh status

# Check service health
./opentranscribe.sh health
```

Every container should show `Up`, and those with a health check should report `(healthy)`: `opentranscribe-postgres`, `-redis`, `-minio`, `-opensearch`, `-backend`, `-celery-worker` and the other `-celery-*` workers, `-flower`, `-frontend` and `-docs`. Every deployment also runs an `ot-engine` container; check it with `./opentr.sh engine healthcheck --ready` (the engine models come from `./scripts/ops/download-models.sh`).

Check logs with `./opentranscribe.sh logs [service]`.

### Step 7: Access the Application

Open your browser and navigate to:

- **Web Interface**: http://localhost:5173 (`FRONTEND_PORT`)
- **API Documentation**: http://localhost:5174/api/docs (`BACKEND_PORT`; off on hardened/production deployments unless `ENABLE_API_DOCS=true`)
- **Task Monitor** (Flower): http://localhost:5175/flower (`FLOWER_PORT`; login `FLOWER_USER` / `FLOWER_PASSWORD`)
- **Object store console** (the `minio` service): http://localhost:5179 (`MINIO_CONSOLE_PORT`, loopback only)
- **OpenSearch**: http://localhost:5180 (`OPENSEARCH_PORT`, loopback only)

PostgreSQL (5176), Redis (5177) and the object store API (5178) are also published on loopback only.

To sign in the first time, use the bootstrap administrator: `admin@example.com` (or `INITIAL_ADMIN_EMAIL`) with `INITIAL_ADMIN_PASSWORD` if you set one in `.env`, otherwise the random password the backend logs once at first start (`./opentranscribe.sh logs backend`). See [Quick Start](../getting-started/quick-start.md#1-sign-in-as-the-bootstrap-administrator).

Docker Compose Structure: see [Compose files and deployment overlays](../configuration/compose-overlays.md).

## Day-to-day operation

`./opentranscribe.sh` with no arguments lists every command (`start`, `stop`, `restart`, `status`, `health`, `logs`, `shell`, `backup`, `restore`, `update`, `update-full`, `setup-ssl`, `compose-files`, `footprint`, `doctor`). The source-checkout script `./opentr.sh` has its own set, including `restart-backend`, `restart-frontend` and the other developer commands.

- **Update, roll back, versions:** [Upgrading](../operations/upgrading.md). Run `./opentranscribe.sh backup` first.
- **Backups, restore, volumes:** [Backup and restore](../operations/backup-restore.md).
- **HTTPS:** browser microphone recording needs HTTPS from another device. `./opentranscribe.sh setup-ssl` then `./opentranscribe.sh restart`; see [NGINX Setup](../configuration/nginx-setup.md) and [Small Business LAN](./small-business-lan.md).
- **Ports and custom ports:** [Ports, services and proxy routes](../configuration/ports-and-services.md#custom-ports).

## Troubleshooting

Port conflicts, out-of-memory errors, GPU detection and permission problems: [Troubleshooting](./troubleshooting.md) and [GPU Setup](./gpu-setup.md). Start with `./opentranscribe.sh logs`.

## Next Steps

[Hardware Requirements](./hardware-requirements.md), [GPU Setup](./gpu-setup.md), [Configuration](../configuration/environment-variables.md), [FAQ](../faq.md).
