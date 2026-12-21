# Hardware Requirements

OpenTranscribe is designed to run on a wide range of hardware configurations, from minimal setups to high-performance systems. This guide outlines the requirements and recommendations for different use cases. The installer also sizes the stack to the host with a deployment footprint (`tiny`, `small` or `standard`); see [Deployment footprints](../operations/footprints.md) for who each is for and the memory and GPU it expects.

:::tip[Full image or lite image?]
What you need depends on which variant you install. The **full** image transcribes and detects speakers on this server with the engine (a GPU makes it fast; it also runs on CPU). The **lite** image never transcribes or detects speakers locally: both are done by cloud providers you configure, so it needs no GPU but does need a cloud provider account and an internet connection. See [Deployment Variants](./deployment-variants.md) to choose.
:::

## Minimum Requirements

### Basic CPU-Only Setup

For small-scale testing or low-volume transcription work with the full image running on CPU (the engine's CPU Whisper, no cloud account needed):

- **CPU**: Modern x86-64 processor (4+ cores)
- **RAM**: 8GB minimum
- **Storage**: 20GB free space (10GB for Docker images, 10GB for models and data)
- **Operating System**: Linux, macOS, or Windows with [WSL 2](./windows-wsl.md)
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
- **GPU**: NVIDIA GPU with 8GB+ VRAM (the minimum for the default models; 12GB is the smallest card measured)
  - RTX 30/40 series (12-24GB), Tesla T4 (16GB), RTX A4000/A5000/A6000 (16-48GB)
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
The engine leases VRAM to each model from one budget, evicts idle models to make room and refuses what cannot fit, with the reason. For the default models (Whisper `large-v3-turbo` with speaker detection):

- **12 GB or more**: the engine was measured on a 12 GB card (RTX 3080 Ti), with the full Whisper lane.
- **8 GB**: the minimum. The budget holds a smaller Whisper lane than on 12 GB, and leaves out the device audio buffer and live diarization's own model copy. This is computed from the engine's memory leases and has not been measured on an 8 GB card. When the lane size was lowered in a measurement on the 12 GB card, a lane of 4 groups was 10 to 20 percent slower for one job and a lane of 2 groups about 1.5 to 1.7 times slower, both slower again when jobs share the lane. Little memory is left over, so another program on the card, a desktop session included, can leave too little for transcription.
- **6 GB or less**: the default models do not fit, and the engine fails its budget check at start, naming `gpu.vram_budget_mb`.
- **4 GB**: a light Whisper model fits through the [4 GB class](../operations/engine-preview.md#classes-a-4-gb-budget-and-the-light-whisper-models), for transcription only; speaker detection does not fit on the card.

A card with memory to spare can be shared with another program (a local LLM, for example): the engine reads what other processes hold and takes only the rest. See [Engine](../operations/engine-preview.md) for the budget and profiles.
:::

:::info[Low-VRAM cards and macOS]
There is no hybrid mode any more: a card too small for the default models is refused rather than switched to a CPU model behind your back. Use the 4 GB class with a light Whisper model, run the CPU path, or use the lite image with a cloud provider.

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

**Performance**:
- Without `--gpu-scale`: one engine on one card; extra GPUs serve other work (a local LLM, for example)
- With `--gpu-scale`: one engine per listed card, each with its own jobs and live slots; see [Multi-GPU Scaling](../configuration/multi-gpu-scaling.md#throughput)

## Storage Considerations

### Model Cache

AI models are cached locally to avoid re-downloading:

| Model Category | Approx. size | Purpose |
|----------------|------|---------|
| Engine model sets (`MODEL_CACHE_DIR/engine`) | several GB | Whisper (default `large-v3-turbo`) and Parakeet, speaker detection and voiceprints, voice activity, search embeddings, reranking, personal-data detection and toxicity |
| Sentence Transformers | ~80MB | Semantic search fallback |
| NLTK Data | ~13MB | Text processing |

Every engine model is ungated and pinned by sha256, so no account is needed. The engine models total several GB, and each extra Whisper model you select adds to that, so plan for 10GB. A GPU install also gets the [NVIDIA streaming models](../features/local-transcription-models.md#the-streaming-models-are-installed-by-default) for live transcription, another 4.8 GB download and 9.9 GB of disk, unless `OT_ENGINE_STREAMING_MODELS=false`. Which are fetched is covered in [Docker Compose Installation](./docker-compose.md#step-4-download-ai-models-optional-but-recommended) and [Offline Installation](./offline-installation.md).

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

The Ports reference is on [Ports, services and proxy routes](../configuration/ports-and-services.md#ports).

## Operating system support

Linux (Ubuntu 20.04+, Debian 11+, RHEL 8+) with an NVIDIA GPU is the best-supported platform; Windows 10/11 works through [WSL 2](./windows-wsl.md) CUDA. macOS has no GPU passthrough in Docker, so use the `--lite` image there (see [Deployment Variants](./deployment-variants.md)). To scale up, see [Multi-GPU Scaling](../configuration/multi-gpu-scaling.md); for a NAS, the overlay is `deploy/compose/docker-compose.nas.yml` ([Fresh Deployments](../operations/fresh-deployments.md)).

## Next Steps

- [Deployment Variants](./deployment-variants.md) - Choose the full or lite image
- [Docker Compose Installation](./docker-compose.md) - Install OpenTranscribe
- [GPU Setup](./gpu-setup.md) - Configure NVIDIA GPU support
- [Environment Variables](../configuration/environment-variables.md) - Optimize configuration
- [Multi-GPU Scaling](../configuration/multi-gpu-scaling.md) - Scale transcription throughput
