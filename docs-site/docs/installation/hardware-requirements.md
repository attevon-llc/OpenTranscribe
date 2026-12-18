# Hardware Requirements

OpenTranscribe is designed to run on a wide range of hardware configurations, from minimal setups to high-performance systems. This guide outlines the requirements and recommendations for different use cases.

:::tip[Full image or lite image?]
What you need depends on which variant you install. The **full** image transcribes and detects speakers on this server with the engine (a GPU makes it fast; it also runs on CPU). The **lite** image never transcribes or detects speakers locally: both are done by cloud providers you configure, so it needs no GPU but does need a cloud provider account and an internet connection. See [Deployment Variants](./deployment-variants.md) to choose.
:::

## Minimum Requirements

### Basic CPU-Only Setup

For small-scale testing or low-volume transcription work with the full image running on CPU (the engine's CPU Whisper, no cloud account needed):

- **CPU**: Modern x86-64 processor (4+ cores)
- **RAM**: 8GB minimum
- **Storage**: 20GB free space (10GB for Docker images, 10GB for models and data)
- **Operating System**: Linux, macOS, or Windows with WSL2
- **Docker**: Docker Engine with the Docker Compose v2 plugin (`docker compose`)

**Performance**:
- The speed of the engine's CPU Whisper is not measured yet; expect it to be far slower than a GPU, and slower again on fewer cores
- Suitable for: Testing, development, occasional use
- Speaker detection on this server also runs on the CPU when a user's speaker-detection setting asks for it; choose Off in Settings to skip it

If you would rather send audio to a cloud provider than transcribe on CPU, the lite image needs no GPU either; see [Deployment Variants](./deployment-variants.md).

:::warning[CPU-Only Limitations]
CPU-only mode is far slower than GPU acceleration, which runs at tens of times realtime. For production use or regular transcription work, GPU acceleration is strongly recommended.
:::

## Recommended Configuration

### GPU-Accelerated Setup

For regular use and production deployments:

- **CPU**: Modern multi-core processor (8+ cores recommended)
- **RAM**: 16GB minimum, 32GB recommended
- **GPU**: NVIDIA GPU with 8GB+ VRAM
  - RTX 3060 (12GB) - Good entry-level option
  - RTX 3080/3090 (10-24GB) - Excellent performance
  - RTX 4070/4080/4090 (12-24GB) - Best consumer GPUs
  - Tesla T4 (16GB) - Good for servers/cloud
  - A4000/A5000/A6000 (16-48GB) - Professional workstations
- **NVIDIA driver**: 570 or newer (the engine image bundles its CUDA runtime libraries; no host CUDA toolkit is needed). See [GPU Setup](./gpu-setup.md)
- **Storage**: 50GB+ free space
  - 15GB for Docker images
  - 2-5GB for AI models (cached locally, see [Model Cache](#model-cache))
  - the rest for media files and database
- **Network**: 100Mbps+ for YouTube downloads

**Performance**:
- A preliminary single-pass measurement on a 12 GB RTX 3080 Ti (Whisper `large-v3-turbo`, three AMI and ICSI meetings one at a time, full pipeline with speaker detection) ran at roughly 80 to 130 times realtime; several files at once finished faster in total. On the same card, for two of those meetings in an earlier pass, the previous Python pipeline ran at 41 and 42 times realtime against the engine's 106 and 88 ([Engine kernels](../developer-guide/engine-kernels.md#what-the-kernels-bought-measured)). It is not a guarantee: speed depends on the card, the model, the file and what else shares the card.
- Suitable for: Production use, high-volume transcription

:::tip[GPU memory]
The engine leases VRAM to each model from one budget, evicts idle models to make room and refuses a job that cannot fit, with the reason. Measured on a 12 GB card with the budget set to simulate smaller cards:

- **8 GB**: the whole engine runs at full speed, with three jobs at once.
- **About 6.6 GB**: runs with a lane of 4 groups, 10 to 20 percent slower for one job.
- **About 6.2 GB**: runs with a lane of 2 groups, about 1.5 to 1.7 times slower for one job. Both slow down further when jobs share the lane.
- **6 GB or less**: no Whisper transcription; the engine refuses the job instead of running out of memory.
- **4 GB**: speaker detection alone fits; transcription does not.

A card shared with another program (a local LLM, for example) is fine: the engine reads what other processes hold and takes only the rest. See [Engine](../operations/engine-preview.md) for the budget and profiles.
:::

:::info[Low-VRAM cards and macOS]
There is no hybrid mode any more: a card too small for Whisper is refused for transcription rather than switching to a CPU model behind your back. Choose a cloud transcription provider for it (speaker detection still runs on the card), or run the CPU path.

On **macOS (Apple Silicon)**, Docker Desktop has no Metal/GPU passthrough, so every container is CPU-only there, and the image built for Apple Silicon is the `--lite` image, which transcribes and detects speakers with cloud providers only; see [Deployment Variants](./deployment-variants.md).
:::

## High-Performance Configuration

### Multi-GPU Setup

For maximum throughput and parallel processing:

- **CPU**: High-end multi-core processor (16+ cores)
- **RAM**: 64GB+ for optimal performance
- **GPUs**: Multiple NVIDIA GPUs (2-4 recommended)
  - One GPU for the engine (transcription, speaker detection, voiceprints, search embeddings)
  - Separate GPU for LLM inference (if using local LLM)
- **Storage**: NVMe SSD with 200GB+ free space
- **Network**: 1Gbps+ for bulk operations

**Multi-GPU Configuration Example**:
```bash
# Example: 3 GPU setup
GPU 0: RTX A6000 (49GB) - Local LLM inference
GPU 1: RTX 3080 Ti (12GB) - An engine
GPU 2: RTX A6000 (49GB) - A second engine (ENGINE_GPU_DEVICE_IDS=1,2 with --gpu-scale)
```

See [Multi-GPU Scaling](../configuration/multi-gpu-scaling.md) for configuration details.

**Performance**:
- Without `--gpu-scale`: one engine on one card; extra GPUs serve other work (a local LLM, for example)
- With `--gpu-scale`: one engine per listed card, each with its own jobs and live slots; see [Multi-GPU Scaling](../configuration/multi-gpu-scaling.md#throughput)

## Cloud & Server Deployments

### Cloud Instances

A single-GPU instance with a 16GB card (for example AWS `g4dn`, NVIDIA T4) is the usual starting point. Spot instances and stopping idle instances cut cost.

### Self-Hosted Server

For on-premise deployments:

- **Form Factor**: Rackmount server or workstation
- **CPU**: Xeon or EPYC processor (12-32 cores)
- **RAM**: 64-128GB ECC memory
- **GPU**: Professional GPUs (A4000, A5000, A6000 series)
- **Storage**:
  - 500GB-2TB NVMe SSD for OS and Docker
  - 4-16TB HDD/SSD for media storage
  - RAID configuration for redundancy
- **Network**: 10GbE for NAS integration
- **Power**: Redundant PSU recommended
- **Cooling**: Adequate cooling for GPU workloads

## Storage Considerations

### Model Cache

AI models are cached locally to avoid re-downloading:

| Model Category | Approx. size | Purpose |
|----------------|------|---------|
| Engine model sets (`MODEL_CACHE_DIR/engine`) | several GB | Whisper (default `large-v3-turbo`) and Parakeet, speaker detection and voiceprints, voice activity, search embeddings, reranking, personal-data detection and toxicity |
| Sentence Transformers | ~80MB | Semantic search fallback |
| NLTK Data | ~13MB | Text processing |

Every engine model is ungated and pinned by sha256, so no account is needed. The engine models total several GB, and each extra Whisper model you select adds to that, so plan for 10GB. Which are fetched is covered in [Docker Compose Installation](./docker-compose.md#step-4-download-ai-models-optional-but-recommended) and [Offline Installation](./offline-installation.md).

**Configuration**: Set `MODEL_CACHE_DIR` in `.env` (default: `./models`)

### Media Storage

Plan storage based on your use case:

| Content Type | Typical Size | 100 Files | 1000 Files |
|--------------|-------------|-----------|------------|
| Audio (podcast) | 50-100MB | 5-10GB | 50-100GB |
| Video (meeting) | 200-500MB | 20-50GB | 200-500GB |
| Video (1080p) | 1-2GB | 100-200GB | 1-2TB |
| Video (4K) | 4-8GB | 400-800GB | 4-8TB |

Add 10-20% overhead for:
- Database storage (transcripts, metadata)
- OpenSearch indices
- Generated waveforms and thumbnails

## Network Requirements

### Bandwidth

- **Minimum**: 10Mbps for basic operation
- **Recommended**: 100Mbps+ for YouTube downloads
- **Optimal**: 1Gbps for bulk operations and NAS integration

### Ports

The following ports must be available:

| Service | Default Port | Purpose |
|---------|-------------|---------|
| Frontend | 5173 | Web interface |
| Backend API | 5174 | API endpoints |
| Flower | 5175 | Task monitoring |
| PostgreSQL | 5176 | Database (loopback only) |
| Redis | 5177 | Task queue (loopback only) |
| MinIO | 5178 (API), 5179 (console) | Object storage (loopback only) |
| OpenSearch | 5180 (API), 5181 (admin) | Search engine (loopback only) |
| Docs | 5183 | Embedded documentation site |

Each is set by a `*_PORT` variable in `.env` (for example `FRONTEND_PORT`, `POSTGRES_PORT`).

## Operating System Support

### Officially Supported

- **Linux**: Ubuntu 20.04+, Debian 11+, RHEL 8+, CentOS Stream 9+
- **macOS**: macOS 12+ (CPU-only, no NVIDIA GPU support)
- **Windows**: Windows 10/11 with WSL2 (GPU support via WSL2 CUDA)

### GPU Support by Platform

| Platform | NVIDIA GPU | Notes |
|----------|------------|-------|
| Linux | ✅ Full support | Best performance |
| macOS | N/A — no Docker Metal passthrough | The `--lite` image: cloud transcription and speaker detection, no local Whisper, no MPS acceleration in a container |
| Windows | ✅ via WSL2 | CUDA in WSL2 required |

## Verification Commands

Check your system meets requirements:

```bash
# Check Docker version
docker --version
docker compose version

# Check NVIDIA GPU
nvidia-smi

# Check available memory
free -h

# Check disk space
df -h

# Check CPU cores
nproc
```

## Performance Benchmarks

Real-world performance examples:

Speed is measured per release and card; the preliminary figures for the current engine are under [GPU Setup](./gpu-setup.md#performance). Concurrent-job counts depend on VRAM: a 12 GB card runs several jobs at once, and a 48 GB card leaves room for a local LLM beside the engine.

## Upgrade Paths

### CPU → GPU

Simplest upgrade for dramatic performance improvement:

1. Add NVIDIA GPU (8GB+ VRAM)
2. Install the NVIDIA driver and the NVIDIA Container Toolkit (see [GPU Setup](./gpu-setup.md))
3. Update `.env` with `GPU_DEVICE_ID`
4. Restart OpenTranscribe

**Performance gain**: transcription tens of times faster than on the CPU

### Single GPU → Multi-GPU

For scaling throughput:

1. Put the engine on the largest card (`ENGINE_GPU_DEVICE_ID`)
2. Give a second card to a local LLM, if you run one
3. Or run one engine per card with [Multi-GPU Scaling](../configuration/multi-gpu-scaling.md) (`--gpu-scale`, `ENGINE_GPU_DEVICE_IDS`)

**Performance gain**: each added engine adds its card's worth of jobs and live sessions; one file still runs on one engine.

### Local Storage → NAS

For enterprise deployments:

1. Set up NAS with 10GbE connection
2. Mount NAS storage on Docker host
3. Configure the NAS overlay (`deploy/compose/docker-compose.nas.yml`, auto-loaded from `.env` —
   see [Fresh Deployments](../operations/fresh-deployments.md)) and set `MODEL_CACHE_DIR`
4. Migrate existing data

**Benefits**: Centralized storage, easier backups, unlimited expansion

## Next Steps

- [Deployment Variants](./deployment-variants.md) - Choose the full or lite image
- [Docker Compose Installation](./docker-compose.md) - Install OpenTranscribe
- [GPU Setup](./gpu-setup.md) - Configure NVIDIA GPU support
- [Environment Variables](../configuration/environment-variables.md) - Optimize configuration
- [Multi-GPU Scaling](../configuration/multi-gpu-scaling.md) - Scale transcription throughput
