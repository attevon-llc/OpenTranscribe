# OpenTranscribe Offline Installation Guide

Complete guide for deploying OpenTranscribe on air-gapped systems with no internet access.

## Table of Contents

- [Overview](#overview)
- [System Requirements](#system-requirements)
- [Building the Offline Package](#building-the-offline-package)
- [Installing on Air-Gapped System](#installing-on-air-gapped-system)
- [Configuration](#configuration)
- [Usage](#usage)
- [Troubleshooting](#troubleshooting)
- [Maintenance](#maintenance)
- [Uninstallation](#uninstallation)

## Overview

The OpenTranscribe offline package provides a complete, self-contained deployment solution for air-gapped environments. The package includes:

- All Docker container images
- Pre-downloaded AI models (~40GB)
  - The engine's pinned model sets (transcription, speaker diarization, search embeddings,
    chat reranking, content redaction), verified by `ot-engine models verify`
  - `punkt_tab` sentence-boundary data for the engine's sentence splitter, which an
    airgapped host cannot fetch later — `download-models.sh` is what puts it in the
    package (issue #491)
- Configuration files and templates
- Installation and management scripts
- Complete documentation

**Package Size:** 15-20GB compressed (tar.xz), ~65GB uncompressed (compression optional)

## System Requirements

### Build System (Internet-Connected)
Required to create the offline package:

- Ubuntu 20.04+ or similar Linux distribution
- Docker 20.10+
- Docker Compose v2+
- 100GB free disk space
- Fast internet connection

### Target System (Air-Gapped)
System where OpenTranscribe will be installed:

- Ubuntu 20.04+ (recommended) or compatible Linux distribution
- Docker 20.10 or later
- Docker Compose v2+
- NVIDIA GPU with CUDA support (recommended)
  - Minimum: 8GB VRAM
  - Recommended: 16GB+ VRAM
- NVIDIA GPU driver 570 or newer. The engine image bundles its CUDA runtime libraries, so no host CUDA toolkit is needed
- NVIDIA Container Toolkit
- 80GB free disk space
- 16GB RAM minimum (32GB recommended)
- CPU: 4+ cores recommended

**Note:** OpenTranscribe can run without a GPU in CPU mode, but transcription will be significantly slower.

## Building the Offline Package

### Prerequisites

1. **Clone Repository:**
   ```bash
   git clone https://github.com/attevon-llc/OpenTranscribe.git
   cd OpenTranscribe
   ```

### Build Process

1. **Run the Build Script:**
   ```bash
   ./scripts/build/build-offline-package.sh
   ```

   The script will:
   - Validate system requirements
   - Pull all required Docker images from DockerHub
   - Download and verify the engine's model sets with `scripts/ops/download-models.sh` (ungated; no account or token)
   - Package configuration files and scripts
   - **Prompt for compression** (optional - see below)
   - Create integrity checksums

2. **Compression Options:**

   At the end of the build, you'll be prompted:
   ```
   Do you want to compress the package now? (y/n):
   ```

   **Option 1: Compress Now (recommended for transfer)**
   - Takes 30-60 minutes using all CPU threads
   - Creates `.tar.xz` file (15-20GB)
   - Best for network transfer or USB

   **Option 2: Skip Compression**
   - Saves time if testing locally
   - Leaves uncompressed directory (~65GB)
   - Can compress manually later if needed
   - Useful for fast local network transfers

3. **Build Duration:**
   - Image pulling: 10-20 minutes
   - Model downloading: 30-60 minutes
   - Compression: 30-60 minutes (if selected)
   - **Total: 1-2 hours (with compression)**
   - **Total: 30-90 minutes (without compression)**

4. **Output:**

   **If compressed:**
   ```
   offline-package-build/linux/
   ├── opentranscribe-offline-v{version}.tar.xz      (~15-20GB)
   └── opentranscribe-offline-v{version}.tar.xz.sha256
   ```

   **If uncompressed:**
   ```
   offline-package-build/linux/
   ├── opentranscribe-offline-v{version}/            (~65GB directory)
   └── opentranscribe-offline-v{version}.sha256
   ```

5. **Verify Package:**

   **If compressed:**
   ```bash
   cd offline-package-build/linux
   sha256sum -c opentranscribe-offline-v*.tar.xz.sha256
   ```

   **If uncompressed:**
   ```bash
   cd offline-package-build/linux
   # Checksums are stored in the .sha256 file for individual verification
   ```

6. **Manual Compression (Optional):**

   If you skipped compression, you can compress later:
   ```bash
   cd offline-package-build/linux
   tar -cf - opentranscribe-offline-v* | xz -9 -T0 > opentranscribe-offline-v{version}.tar.xz
   sha256sum opentranscribe-offline-v*.tar.xz > opentranscribe-offline-v*.tar.xz.sha256
   ```

### Transfer to Air-Gapped System

Transfer the package to your air-gapped system using your preferred method:

**If compressed:**
- Transfer both `.tar.xz` and `.tar.xz.sha256` files
- USB drive, network transfer, or physical media

**If uncompressed:**
- Transfer entire directory or compress first (see manual compression above)
- For directory transfer: use rsync, network share, or external drive

## Installing on Air-Gapped System

### Pre-Installation Setup

1. **Install Docker** (if not already installed):
   ```bash
   # Follow Docker's official installation guide for your distribution
   # https://docs.docker.com/engine/install/ubuntu/
   ```

2. **Install NVIDIA Drivers and Container Toolkit** (for GPU support):
   ```bash
   # Install NVIDIA drivers (if not already installed)
   ubuntu-drivers devices
   sudo ubuntu-drivers autoinstall

   # Install NVIDIA Container Toolkit
   # https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html
   ```

3. **Verify GPU Setup:**
   ```bash
   nvidia-smi
   docker run --rm --gpus all nvidia/cuda:12.8.0-base-ubuntu22.04 nvidia-smi
   ```

### Installation Steps

1. **Extract Package (if compressed):**

   **If you have a compressed `.tar.xz` file:**
   ```bash
   tar -xf opentranscribe-offline-v*.tar.xz
   cd opentranscribe-offline-v*/
   ```

   **If you transferred the uncompressed directory:**
   ```bash
   cd opentranscribe-offline-v*/
   ```

2. **Run Installer:**
   ```bash
   sudo ./install.sh
   ```

   The installer will:
   - Validate system requirements
   - Verify package integrity
   - Load Docker images (15-30 minutes)
   - Install files to `/opt/opentranscribe/`
   - Copy AI models (10-20 minutes)
   - Create configuration file
   - Set proper permissions

3. **Installation Duration:**
   - System validation: 1-2 minutes
   - Docker image loading: 15-30 minutes
   - Model installation: 10-20 minutes
   - **Total: 30-60 minutes**

4. **Post-Installation:**
   The installer will display next steps when complete.

## Configuration

### Required Configuration

1. **Edit Environment File:**
   ```bash
   sudo nano /opt/opentranscribe/.env
   ```

2. **No Hugging Face token or account is needed**, on the build machine or here. The installer
   package's compose overlay sets `HF_HUB_OFFLINE=1` on every service and the models (including
   the speaker-detection models) are already in `/opt/opentranscribe/models/`, so nothing is
   downloaded at runtime.

### Optional Configuration

The `.env` file contains auto-detected settings. You may customize:

**Security Settings:**
- `POSTGRES_PASSWORD` - Database password (auto-generated)
- `MINIO_ROOT_PASSWORD` - Object storage password (auto-generated)
- `JWT_SECRET_KEY` - JWT signing key (auto-generated)

**AI Model Settings:**
- `WHISPER_MODEL` - Whisper model (default and the one the package provisions: `large-v3-turbo`).
  Under the default **Auto** engine setting, files in a language Parakeet covers go to Parakeet
  and the rest to Whisper; both run in the engine.

**Hardware Settings (auto-detected).** Batch size, precision and device placement are not settings: the engine derives them from the card it opens (see the Engine page of the documentation).
- `GPU_DEVICE_ID` - GPU to use (default: 0); the engine takes `ENGINE_GPU_DEVICE_ID`, which defaults to it
- `FORCE_CPU_MODE=true` - keep a GPU host on the engine's CPU path

**LLM Integration (optional):**
For AI summarization and speaker identification features:
- `LLM_PROVIDER` - Provider (openai, anthropic, openrouter)
- Provider-specific API keys and settings

**Note:** LLM features need a reachable LLM server. On an air-gapped network that means a local one (for example vLLM or Ollama); leave `LLM_PROVIDER` empty for transcription only.

**Neural Search Settings:**
- The engine computes search embeddings (`all-MiniLM-L6-v2`, part of its pinned model sets), so
  neural search works offline with no OpenSearch model download (`SEARCH_EMBEDDING_PROVIDER=remote`, the default)
- Supports both full-text and neural/semantic search queries
- No additional configuration needed for offline neural search support

### Port Configuration

Default ports (configurable in `.env`):
- Frontend: `5173` (`FRONTEND_PORT`)
- Backend API: `5174` (`BACKEND_PORT`)
- Flower (task monitor): `5175` (`FLOWER_PORT`)
- Docs site: `5183` (`DOCS_PORT`)
- Database: `5176` (`POSTGRES_PORT`, localhost only)
- Redis: `5177` (`REDIS_PORT`, localhost only)
- MinIO: `5178` (`MINIO_PORT`, localhost only)
- MinIO Console: `5179` (`MINIO_CONSOLE_PORT`, localhost only)
- OpenSearch: `5180` (`OPENSEARCH_PORT`, localhost only)

## Usage

### Starting OpenTranscribe

```bash
cd /opt/opentranscribe
sudo ./opentr.sh start
```

**Access the application:** http://localhost:5173

### Management Commands

All commands run from `/opt/opentranscribe/`:

**Basic Operations:**
```bash
sudo ./opentr.sh start              # Start all services
sudo ./opentr.sh stop               # Stop all services
sudo ./opentr.sh restart            # Restart all services
sudo ./opentr.sh status             # Show service status
sudo ./opentr.sh logs               # View all logs (Ctrl+C to exit)
sudo ./opentr.sh logs backend       # View specific service logs
```

**Service Management:**
```bash
sudo ./opentr.sh restart-backend    # Restart backend services only
sudo ./opentr.sh restart-frontend   # Restart frontend only
sudo ./opentr.sh shell backend      # Open shell in backend container
```

**Maintenance:**
```bash
sudo ./opentr.sh health              # Check health of all services
sudo ./opentr.sh backup              # Create database backup
sudo ./opentr.sh clean               # Remove stopped containers and unused volumes
sudo docker system prune -a          # Clean up unused Docker resources
```

### First-Time Setup

1. Start OpenTranscribe:
   ```bash
   cd /opt/opentranscribe
   sudo ./opentr.sh start
   ```

2. Wait for services to start (~30 seconds):
   ```bash
   sudo ./opentr.sh health
   ```

3. Access web interface: http://localhost:5173

4. Create your first user account through the web interface

5. Upload an audio or video file to test transcription

### Monitoring

**Service Status:**
```bash
sudo ./opentr.sh status
```

**Task Monitoring:**
Access Flower dashboard at: http://localhost:5175/flower

**Logs:**
```bash
# All services
sudo ./opentr.sh logs

# Specific service
sudo ./opentr.sh logs celery-worker

# Follow logs in real-time
sudo ./opentr.sh logs -f backend
```

## Troubleshooting

### Services Won't Start

**Check Docker status:**
```bash
sudo systemctl status docker
sudo systemctl start docker
```

**Check service logs:**
```bash
cd /opt/opentranscribe
sudo ./opentr.sh logs
```

**Check service health:**
```bash
sudo ./opentr.sh health
```

### GPU Not Detected

**Verify NVIDIA drivers:**
```bash
nvidia-smi
```

**Verify Container Toolkit:**
```bash
docker run --rm --gpus all nvidia/cuda:12.8.0-base-ubuntu22.04 nvidia-smi
```

**Check configuration:**
```bash
grep USE_GPU /opt/opentranscribe/.env
```

**Manual GPU enable:**
Edit `/opt/opentranscribe/.env`:
```bash
USE_GPU=true
```

Then restart:
```bash
sudo ./opentr.sh restart
```

### Transcription Fails

**Check that offline mode is on:**
```bash
sudo ./opentr.sh engine healthcheck --ready    # the engine is ready once its models are verified
```

**Check worker logs:**
```bash
sudo ./opentr.sh logs celery-worker
```

**Check Flower dashboard:**
http://localhost:5175/flower

### Out of Memory

**For systems with limited VRAM:** the engine leases VRAM to each model from one budget, evicts
idle models and refuses a job that cannot fit, with the reason in the file's error. Read it with
`sudo ./opentr.sh logs ot-engine`. A card too small for Whisper is refused for transcription; set
`FORCE_CPU_MODE=true` in `/opt/opentranscribe/.env` to run on the CPU instead, then:
```bash
sudo ./opentr.sh restart-backend
```

### Database Issues

**Check database status:**
```bash
sudo ./opentr.sh logs postgres
```

**Access database shell:**
```bash
sudo ./opentr.sh shell postgres
psql -U postgres -d opentranscribe
```

### Port Conflicts

If default ports are in use, edit `/opt/opentranscribe/.env`:
```bash
FRONTEND_PORT=8080     # Change from 5173
BACKEND_PORT=8081      # Change from 5174
# etc.
```

Restart:
```bash
sudo ./opentr.sh restart
```

### Performance Issues

**CPU Mode:** Transcription in CPU mode is 10-50x slower than GPU mode.

**GPU Optimization:**
- Precision and batch size are chosen by the engine from the card it opens; there is nothing to tune in `.env`

**System Resources:**
- Monitor with: `docker stats`
- Increase RAM allocation if needed
- Close other GPU-intensive applications

## Maintenance

### Database Backups

**Create backup:**
```bash
sudo ./opentr.sh backup
```

Backups stored in: `/opt/opentranscribe/backups/`

**Restore backup:**
```bash
cd /opt/opentranscribe
sudo ./opentr.sh start
sudo docker compose -f docker-compose.yml -f deploy/compose/docker-compose.offline.yml exec -T postgres psql -U postgres -d opentranscribe < backups/backup_file.sql
```

### Updates

For offline systems, updates require a new offline package:

1. Build new package on internet-connected system
2. Transfer to air-gapped system
3. Stop OpenTranscribe: `sudo ./opentr.sh stop`
4. Backup data: `sudo ./opentr.sh backup`
5. Extract new package and run installer
6. Restore data if needed

### Logs Management

**View disk usage:**
```bash
docker system df
```

**Clean old logs:**
```bash
sudo docker system prune -a
```

**Rotate logs:**
Docker automatically rotates logs, but you can manually clean:
```bash
docker system prune -a
```

### Model Updates

To update AI models, you need internet access or a new model package:

1. Stop services: `sudo ./opentr.sh stop`
2. Replace `/opt/opentranscribe/models/` with the `models/` directory of the new package (the
   engine's sets are pinned by sha256 in its manifest, so loose files from elsewhere fail verification)
3. Start services: `sudo ./opentr.sh start`, then `sudo ./opentr.sh engine healthcheck --ready`

## Uninstallation

### Automated Uninstallation (Recommended)

**Run the uninstall script:**
```bash
cd /opt/opentranscribe
sudo ./uninstall.sh
```

The uninstall script will:
- Offer to create a database backup before removal
- Stop all OpenTranscribe services
- Remove Docker volumes (with confirmation)
- Optionally remove Docker images
- Remove the installation directory `/opt/opentranscribe/`
- Optionally clean up unused Docker resources

This is the safest and most complete way to uninstall OpenTranscribe.

### Manual Uninstallation

If you prefer to uninstall manually or the script is unavailable:

**Stop and remove services:**
```bash
cd /opt/opentranscribe
sudo ./opentr.sh stop
sudo docker compose -f docker-compose.yml -f deploy/compose/docker-compose.offline.yml down -v
```

**Remove installation:**
```bash
sudo rm -rf /opt/opentranscribe
```

**Remove Docker images (optional):**
```bash
docker rmi davidamacey/opentranscribe-backend:latest
docker rmi davidamacey/opentranscribe-frontend:latest
docker rmi postgres:17.12-alpine redis:8.2.11-alpine3.22
docker rmi docker.io/pgsty/silo:RELEASE.2026-10-26T00-00-00Z@sha256:7bb2aff6b89efe1cb1303c10fc21d579447434ed06649ac9ec05a5e2dbf30ad7
docker rmi opensearchproject/opensearch:3.10.1
```

**Clean Docker system:**
```bash
docker system prune -a
docker volume prune
```

## Additional Resources

### File Locations

- Installation: `/opt/opentranscribe/`
- Configuration: `/opt/opentranscribe/.env`
- Database data: Docker volume `opentranscribe_postgres_data`
- Object storage: Docker volume `opentranscribe_minio_data`
- AI models: `/opt/opentranscribe/models/`
- Temp files: `/opt/opentranscribe/temp/`
- Backups: `/opt/opentranscribe/backups/`

### Service Architecture

```
Frontend (NGINX + Svelte)
    ↓
Backend (FastAPI)
    ↓
├── PostgreSQL (Database)
├── MinIO (Object Storage)
├── Redis (Message Queue)
├── OpenSearch (Search Engine)
└── Celery Worker (AI Processing)
        ↓
    Engine (Whisper, Parakeet, speaker detection)
```

### Support

For issues and questions:
- GitHub Issues: https://github.com/attevon-llc/OpenTranscribe/issues
- Documentation: https://github.com/attevon-llc/OpenTranscribe

### License

OpenTranscribe is open source software. See LICENSE file for details.
