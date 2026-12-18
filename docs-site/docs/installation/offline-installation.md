# Offline / Airgapped Installation

OpenTranscribe supports complete offline deployment for airgapped environments, secure facilities, or locations with limited internet access.

## Overview

In offline mode, OpenTranscribe operates without any internet connectivity:
- ✅ Transcription works fully offline
- ✅ Speaker diarization and embeddings work offline — **only if the engine models were included
  in the package you built**. The engine cannot fetch its models air-gapped. See
  [Including the engine](#including-the-engine) below.
- ✅ All AI models cached locally — **when fetched with `scripts/ops/download-models.sh`**.
  Assembling the cache by hand omits the NLTK corpora; see the warning below.
- ✅ No external API calls
- Not supported: YouTube downloads (requires internet)
- Not supported: Cloud LLM providers (use local LLM instead)

## Recommended: build and install the offline package

The maintained route is the packaged one. On an internet-connected checkout of the repository:

```bash
./scripts/build/build-offline-package.sh            # add --local to package locally built images
```

It pulls the images, provisions the models with `scripts/ops/download-models.sh`, and writes `offline-package-build/linux/opentranscribe-offline-v<version>.tar.xz` with a `.sha256` file (the package is tens of GB). On the air-gapped machine, extract it and run `sudo ./install.sh`; the installer loads the images, installs to `/opt/opentranscribe/` and copies the models. Then edit `/opt/opentranscribe/.env` and manage the stack with `sudo ./opentr.sh start` from `/opt/opentranscribe/` (that file is `scripts/ops/opentr-offline.sh`, which builds the base plus offline compose chain for you).

## What the package contains

- The Docker images the stack needs. The list comes from your compose files, so it never goes stale: on the build machine run `docker compose -f docker-compose.yml config --images` (the object-store image is a digest-pinned Silo image; see [Object Storage](../operations/object-storage.md)).
- The AI models, fetched with `./scripts/ops/download-models.sh ./models`: the engine's pinned sets (transcription, speaker detection, embeddings, reranking, redaction; no Hugging Face token needed) and the NLTK corpora. Search embeddings come from the engine's pinned model set, so no OpenSearch neural model is downloaded.
- The compose files, `.env.example`, helper scripts and `deploy/compose/docker-compose.offline.yml`.

:::warning[Do not assemble the model cache by hand]
Fetching only the engine's weights yourself **omits `punkt_tab`**, the sentence-boundary data the engine's sentence splitter loads at runtime. Without it transcripts are chunked by a regex fallback. Run `./scripts/ops/download-models.sh` instead: it does both.
:::

### Including the engine

The Rust engine (`ot-engine`) is the only processing path; there is no fallback to another
engine. It needs its images and its pinned models on the machine:

- The offline compose file names the image `davidamacey/opentranscribe-engine:latest` with
  `pull_policy: never`, so the package must carry that image like the other images.
- The models live in `models/engine` (mounted at `/models/engine`). `./scripts/ops/download-models.sh`
  pulls, exports and verifies every set on the build machine, and writes `engine-provision.json`;
  copy the directory into the package. Without it the engine never becomes ready and jobs fail
  visibly. Check on the target with `./opentr.sh engine healthcheck --ready`.
- The engine's internal secret (`./secrets/ot_engine_internal_secret`) is created by the offline
  installer when it is missing; it is never printed or packaged.

## System requirements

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

## Building the offline package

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
   ```text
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
   ```text
   offline-package-build/linux/
   ├── opentranscribe-offline-v{version}.tar.xz      (~15-20GB)
   └── opentranscribe-offline-v{version}.tar.xz.sha256
   ```

   **If uncompressed:**
   ```text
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

### Offline package builder script

Create complete offline installation packages for air-gapped deployments.

#### Prerequisites

**Internet-connected build system:**
- Docker (running) and Docker Compose v2+
- At least 80 GB free disk space (the script warns and asks to continue below that)
- `tar`, `xz`, `git` installed
- An NVIDIA GPU is used for the model-download container by default (`--gpus all`, or
  `--gpus device=$GPU_DEVICE_ID` when that is set)

#### Usage

```bash
# Run the builder
./scripts/build/build-offline-package.sh [version] [--local]

# Example with custom version (no leading "v": the script adds it)
./scripts/build/build-offline-package.sh 2.0.1

# Without version (uses the git short SHA)
./scripts/build/build-offline-package.sh

# Use locally built images instead of pulling from Docker Hub
./scripts/build/build-offline-package.sh 2.0.1 --local
```

The package carries the engine's pinned model sets (`ops/download-models.sh`), so there is no model
to choose; the script asks only whether to continue on low disk space and whether to compress the
package. Set `OT_IMAGE_TAG` to pin which
application image tag is pulled (default `latest`); the packaged `deploy/compose/docker-compose.offline.yml` is
rewritten to the same tag. `INCLUDE_PASSWORD_BLOCKLIST=false` skips building the breached-password
list (otherwise a multi-hour, resumable API-driven step).

**Warning:** the script `rm -rf`s `./offline-package-build/linux` at the start of every run.

#### What It Does

1. **Validates** commands, Docker and disk space
2. **Pulls** (or, with `--local`, uses) the images:
   - `davidamacey/opentranscribe-backend`, `-frontend` and `-docs` at `${OT_IMAGE_TAG:-latest}`
   - the infrastructure images read from `docker-compose.yml` (postgres, redis, minio, opensearch;
     the pinned versions live there, not here)
3. **Provisions** the AI models with `scripts/ops/download-models.sh` against the build machine's model
   cache (the engine's pinned sets via `ot-engine models`, and the NLTK corpora), copies them into
   the package, and builds the password blocklist
4. **Packages** configuration (`docker-compose.yml`, the offline/gpu-scale/engine-gpu overlays,
   `.env.example`, `frontend/nginx.conf`) and the scripts
5. **Creates** checksums, `package-info.json` and the compressed archive (multi-threaded `xz -9`)

Sizes are dominated by the model sets (the script's own banner estimates 15-20 GB compressed,
~60 GB uncompressed, and 5-40 GB of models); check `du -sh` on the output. The script asks
whether to compress at the end; answering no leaves only the directory and the per-file
`.sha256`.

#### Output

```text
offline-package-build/linux/
├── opentranscribe-offline-v{version}/            (uncompressed package directory)
├── opentranscribe-offline-v{version}.tar.xz      (if you chose to compress)
├── opentranscribe-offline-v{version}.tar.xz.sha256   (if compressed)
└── opentranscribe-offline-v{version}.sha256      (per-file checksums; only if you skipped compression)
```

#### Package Contents

```text
opentranscribe-offline-v{version}/
├── install.sh                          # Installation script (install-offline-package.sh)
├── uninstall.sh                        # uninstall-offline-package.sh
├── opentr-offline.sh                   # Management wrapper (installed as opentr.sh)
├── docker-images/                      # one <image>.tar per image ('/' and ':' become '_'), plus metadata.json
├── models/                             # Pre-downloaded AI models
│   ├── huggingface/  torch/  nltk_data/  sentence-transformers/
│   ├── engine/  password-blocklist/
│   └── model_manifest.json
├── config/
│   ├── docker-compose.yml
│   ├── deploy/compose/docker-compose.offline.yml
│   ├── deploy/compose/docker-compose.gpu-scale.yml
│   ├── deploy/compose/docker-compose.engine-gpu.yml
│   └── nginx.conf
├── scripts/
│   └── common.sh
├── .env.example
├── checksums.sha256
├── package-info.json
└── README-OFFLINE.md
```

There is no `database/init_db.sql` in the package: the schema is created by Alembic on backend
startup.

#### Verification

```bash
cd offline-package-build/linux
sha256sum -c opentranscribe-offline-v*.tar.xz.sha256
```

#### Transfer to Air-Gapped System

Transfer the `.tar.xz` file and `.sha256` checksum file to your offline system using:
- USB drive
- Network file transfer (if available)
- Physical media

---

## Installing on an air-gapped system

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

### Installation script

Installs OpenTranscribe on air-gapped systems with no internet access.

#### Prerequisites (Target System)

- Ubuntu or Debian (the installer warns on any other distribution)
- Docker and Docker Compose v2 (`docker compose`)
- NVIDIA GPU (recommended) with drivers and Container Toolkit; without one it falls back to CPU
- 80GB free disk space (the installer refuses to continue below that)
- Root/sudo access

#### Usage

```bash
# Extract package
tar -xf opentranscribe-offline-v*.tar.xz
cd opentranscribe-offline-v*/

# Run installer
sudo ./install.sh
```

#### Installation Process

1. **System validation** - Checks Docker, Compose, GPU, disk space
2. **Package verification** - Validates `checksums.sha256`
3. **Image loading** - Loads Docker images
4. **File installation** - Copies files to `/opt/opentranscribe/` (the wrapper becomes `opentr.sh`, plus `uninstall.sh`)
5. **Model installation** - Copies AI models and chowns them to `1000:999`
6. **Configuration** - Creates `.env` from `.env.example` with generated secrets and detected GPU settings (`HF_HUB_OFFLINE=1` comes from the offline compose overlay)
7. **Permissions** - Sets file permissions (`.env` is mode 600)

Image loading and model copying are the slow steps (the installer itself warns the model copy can
take 10-20 minutes).

#### Post-Installation

1. Edit configuration:
   ```bash
   sudo nano /opt/opentranscribe/.env
   ```

2. Review the generated settings. No Hugging Face token is needed, here or on the build machine:
   the models are pre-installed, ungated, and the offline compose overlay sets `HF_HUB_OFFLINE=1`.

3. Start services:
   ```bash
   cd /opt/opentranscribe
   sudo ./opentr.sh start
   ```

---

## Offline Configuration

The `deploy/compose/docker-compose.offline.yml` file makes the stack run from what is already on the machine:

- `pull_policy: never` on every service, so only pre-loaded images are used
- `HF_HUB_OFFLINE=1` on the model-using workers, so a missing model fails fast instead of hanging on the network
- Models are read from `MODEL_CACHE_DIR` (`huggingface`, `nltk_data`, `engine`)

It does not disable the download worker or block outbound traffic; features that need the internet (media URL downloads, cloud ASR, cloud LLM providers) simply fail without a connection.

## Local LLM for Offline AI Features

To use AI summarization in offline mode, deploy a local LLM:

### Option 1: vLLM

```bash
# On separate GPU (recommended)
docker run --gpus '"device=0"' -p 8000:8000 \
  vllm/vllm-openai:latest \
  --model <a model you downloaded in advance>
```

### Option 2: Ollama

```bash
# Install Ollama
curl -fsSL https://ollama.com/install.sh | sh

# Pull model (on internet machine, then copy)
ollama pull <model>
```

Configure the provider in **Settings > AI & Chat > LLM Provider Configuration** (the supported route), or as a `.env` fallback:
```bash
LLM_PROVIDER=vllm  # or ollama
VLLM_BASE_URL=http://your-server:8000/v1
```

## Managing an offline installation

Management script for offline OpenTranscribe installations.

### Location

Installed at: `/opt/opentranscribe/opentr.sh`

### Commands

```bash
# Basic operations
sudo ./opentr.sh start [--gpu-scale]    # Start all services (--gpu-scale: multi-GPU workers)
sudo ./opentr.sh stop               # Stop all services
sudo ./opentr.sh restart [--gpu-scale]  # Restart all services
sudo ./opentr.sh status             # Show status
sudo ./opentr.sh logs [service]     # View logs

# Service management
sudo ./opentr.sh restart-backend    # Restart backend only
sudo ./opentr.sh restart-frontend   # Restart frontend only
sudo ./opentr.sh shell [service]    # Open shell in container

# Maintenance
sudo ./opentr.sh health             # Check service health
sudo ./opentr.sh backup             # Create database backup
sudo ./opentr.sh clean              # DESTRUCTIVE: `down -v`, removes containers AND volumes (database); model cache kept
```

### Uninstall

`/opt/opentranscribe/uninstall.sh` (source: `ops/uninstall-offline-package.sh`, run with sudo)
removes the installation. It asks for a typed `yes` first, then prompts separately for a backup,
removing volumes, removing images and a Docker system cleanup. **Destructive:** the volume
removal is `docker compose down -v`, and it ends with `rm -rf /opt/opentranscribe` (models
included).

### Examples

```bash
cd /opt/opentranscribe

# Start and check status
sudo ./opentr.sh start
sudo ./opentr.sh status

# View specific logs
sudo ./opentr.sh logs backend
sudo ./opentr.sh logs celery-worker

# Backup before updates
sudo ./opentr.sh backup

# Restart after config changes
sudo ./opentr.sh restart-backend
```

---

## Updating an offline installation

Build a new package on the internet-connected machine, transfer it and run its installer again.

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

## Verification

```bash
sudo ./opentr.sh status
sudo ./opentr.sh logs backend
```

Then upload a test file through the web UI.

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
grep -E '^(FORCE_CPU_MODE|GPU_DEVICE_ID)=' /opt/opentranscribe/.env
```

**Manual GPU enable:**
Edit `/opt/opentranscribe/.env`:
```bash
FORCE_CPU_MODE=false   # and GPU_DEVICE_ID=<nvidia-smi index>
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

## Uninstalling an offline installation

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

## Windows installer package

This package contains everything needed to install OpenTranscribe on a Windows system with Docker Desktop.

### Prerequisites

Before installation, ensure you have:

1. **Windows 10/11 Pro, Enterprise, or Education** (Home edition requires extra WSL2 setup)
2. **Docker Desktop for Windows** - Installed and running
3. **WSL 2** - Enabled (required by Docker Desktop)
4. **NVIDIA GPU** (Optional but recommended)
   - NVIDIA drivers installed (version 527.41 or higher; the Windows counterpart of Linux 525.60.13 for CUDA 12)
   - CUDA support enabled in Docker Desktop settings
5. **Minimum System Requirements:**
   - 16GB RAM (32GB recommended)
   - 100GB free disk space
   - 4 CPU cores (8 cores recommended)

#### Installation Instructions

##### Step 1: Extract Package on Linux

On your Linux build system, run:
```bash
./scripts/build/build-windows-installer.sh
```

This creates: `windows-installer-build/opentranscribe-windows-v[VERSION]/`

##### Step 2: Transfer to Windows

Transfer the entire folder to your Windows machine using:
- USB drive (formatted as exFAT or NTFS, NOT FAT32)
- Network share
- Cloud storage

##### Step 3: Verify Prerequisites on Windows

Open PowerShell as Administrator and run:
```powershell
.\check-prerequisites.ps1
```

This script checks:
- Docker Desktop installation and status
- WSL 2 configuration
- NVIDIA driver availability
- Disk space
- Memory

If any prerequisites are missing, follow the on-screen instructions to install them.

##### Step 4: Run Inno Setup Compiler

1. Install Inno Setup if not already installed: https://jrsoftware.org/isdl.php
2. Open `installer.iss` in Inno Setup Compiler
3. Click **Build** → **Compile**
4. The installer executable will be created in the output directory

##### Step 5: Run the Installer

1. Double-click the generated `.exe` file
2. Follow the installation wizard
3. **Automatic prerequisite check** runs before installation:
   - Verifies Docker Desktop is running
   - Checks WSL 2 configuration
   - Confirms system resources (RAM, disk, CPU)
   - Detects GPU availability
   - **Installation STOPS if prerequisites fail** (with detailed fix instructions)
4. If prerequisites pass, the installer will:
   - Load Docker images
   - Configure environment variables
   - Start OpenTranscribe services
   - Open the application in your browser

#### Model Cache

AI models are stored in the installation directory under `models/`:
- `models/huggingface/` - faster-whisper weights for the CPU Whisper path
- `models/engine/` - the engine's verified model sets (transcription, speaker detection,
  embeddings, redaction); ungated, no Hugging Face account or token needed
- `models/nltk_data/` - Natural language processing data

Total size: several GB (dominated by the engine's model sets).

#### Uninstallation

To uninstall OpenTranscribe:
1. Run `uninstall_opentranscribe.bat` from the installation directory
2. Or use Windows "Add or Remove Programs"

This will:
- Stop all Docker containers
- Remove Docker images and volumes
- Delete configuration files
- Optionally remove data directories (you will be prompted)

## Limitations

- Cannot download YouTube videos
- Cannot use cloud LLM providers or cloud ASR providers
- Cannot auto-update models
- Cannot provision (or re-provision) the engine models on the air-gapped machine: build the
  package with `./scripts/ops/download-models.sh` so `models/engine/` ships already verified (see above)

## Next Steps

- [Docker Compose Installation](./docker-compose.md)
- [LLM Integration](../features/llm-integration.md)
