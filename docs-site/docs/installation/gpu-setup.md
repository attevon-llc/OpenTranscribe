# GPU Setup

This page covers NVIDIA GPU setup and the GPU environment variables. Commands use `./opentranscribe.sh` (installed deployments); in a source checkout use `./opentr.sh`.

## Performance Impact

**GPU vs CPU Transcription Speed**:

| Hardware | Speed | 1-Hour File | 3-Hour Meeting |
|----------|-------|-------------|----------------|
| **CPU Only** | 0.5-1x realtime | ~60-120 min | ~3-6 hours |
| **NVIDIA GPU** | ~40x realtime | ~1.5 minutes | ~4.5 minutes |

:::tip[About 40x faster]
With GPU acceleration, OpenTranscribe processes audio/video roughly **40 times faster than realtime** end to end (transcription, speaker detection and speaker assignment). Measured on an RTX A6000 with `large-v3-turbo`: 37-40x for single files from 30 minutes to 4 hours, see [`docs/BENCHMARK_RESULTS.md`](https://github.com/attevon-llc/OpenTranscribe/blob/master/docs/BENCHMARK_RESULTS.md). Your figure depends on the GPU, model and file length.
:::

## Prerequisites

### Supported GPUs

OpenTranscribe supports NVIDIA GPUs with CUDA capability:

**Consumer GPUs**:
- RTX 30 Series: 3060 (12GB), 3070 (8GB), 3080 (10-12GB), 3090 (24GB)
- RTX 40 Series: 4060 Ti (16GB), 4070 (12GB), 4080 (16GB), 4090 (24GB)
- GTX 16 Series: 1660 (6GB), 1660 Ti (6GB) - Limited performance

**Professional GPUs**:
- RTX A Series: A2000 (6GB), A4000 (16GB), A5000 (24GB), A6000 (48GB)
- Tesla Series: T4 (16GB), P40 (24GB)
- Data Center: V100 (16-32GB), A100 (40-80GB), H100 (80GB)

**Minimum VRAM**: 6GB (transcription only), 8GB (with speaker diarization)

:::warning[macOS Note]
NVIDIA GPUs are not supported on macOS (Apple deprecated CUDA support). Docker on macOS has no GPU passthrough, so use the `--lite` image with cloud providers; see [Deployment Variants](./deployment-variants.md).
:::

### Software Requirements

- **NVIDIA Driver**: 570 or newer (the image's CUDA 12.8 runtime needs it; see [Hardware Requirements](./hardware-requirements.md))
- **CUDA Toolkit**: not needed on the host. The backend image bundles its own CUDA 12.8 runtime libraries (PyTorch `cu128`, cuDNN 9)
- **Docker**: with the NVIDIA Container Toolkit
- **Operating System**: Linux (best), Windows with WSL2
- **Blackwell cards** (GB10x/GB20x) need the `docker-compose.blackwell.yml` overlay; see [`docs/BLACKWELL_SETUP.md`](https://github.com/attevon-llc/OpenTranscribe/blob/master/docs/BLACKWELL_SETUP.md)

## Linux Installation

### Step 1: Install NVIDIA Drivers

**Ubuntu/Debian**:
```bash
# Add NVIDIA driver PPA
sudo add-apt-repository ppa:graphics-drivers/ppa
sudo apt update

# Install recommended driver
sudo ubuntu-drivers autoinstall

# Or install specific version
sudo apt install nvidia-driver-570

# Reboot required
sudo reboot
```

For other distributions follow NVIDIA's [driver installation guide](https://docs.nvidia.com/datacenter/tesla/driver-installation-guide/).

**Verify driver installation**:
```bash
nvidia-smi
```

Expected output:
```
+-----------------------------------------------------------------------------+
| NVIDIA-SMI 570.86.15    Driver Version: 570.86.15    CUDA Version: 12.8    |
|-------------------------------+----------------------+----------------------+
| GPU  Name        Persistence-M| Bus-Id        Disp.A | Volatile Uncorr. ECC |
| Fan  Temp  Perf  Pwr:Usage/Cap|         Memory-Usage | GPU-Util  Compute M. |
|===============================+======================+======================|
|   0  NVIDIA RTX 3080    Off  | 00000000:01:00.0  On |                  N/A |
| 30%   45C    P8    25W / 320W |    512MiB / 12288MiB |      0%      Default |
+-------------------------------+----------------------+----------------------+
```

### Step 2: Install NVIDIA Container Toolkit

**Ubuntu/Debian**:
```bash
# Add NVIDIA Docker repository
distribution=$(. /etc/os-release;echo $ID$VERSION_ID)
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg

curl -s -L https://nvidia.github.io/libnvidia-container/$distribution/libnvidia-container.list | \
  sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' | \
  sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list

# Install toolkit
sudo apt update
sudo apt install -y nvidia-container-toolkit

# Configure Docker
sudo nvidia-ctk runtime configure --runtime=docker
sudo systemctl restart docker
```

For other distributions follow NVIDIA's [Container Toolkit installation guide](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html).

### Step 3: Verify Docker GPU Access

```bash
# Test GPU access in Docker container
docker run --rm --gpus all nvidia/cuda:12.8.0-base-ubuntu24.04 nvidia-smi
```

If successful, you should see the same `nvidia-smi` output as before.

## Windows (WSL2) Installation

Follow NVIDIA's [CUDA on WSL guide](https://docs.nvidia.com/cuda/wsl-user-guide/). In short: install the NVIDIA driver on the **Windows host** (never inside WSL2), install Docker Desktop with the WSL2 backend and GPU support enabled, and check that `nvidia-smi` works inside the WSL2 distribution.

## OpenTranscribe GPU Configuration

### Automatic Configuration (Recommended)

The one-liner installer automatically detects and configures GPU settings:

```bash
curl -fsSL https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/master/setup-opentranscribe.sh | bash
```

The installer will:
- Detect the NVIDIA GPU
- Test GPU accessibility
- Configure optimal settings in `.env`
- Set the CUDA device ID
- Enable GPU processing

### Manual Configuration

The defaults detect the hardware at runtime; set a value only to override it. Edit `.env`:

```bash
# auto (default) | cuda | mps | cpu
TORCH_DEVICE=auto
# auto (default) | float16 | float32 | int8
COMPUTE_TYPE=auto
# auto (default) | true | false  (not listed in .env.example)
USE_GPU=auto
# Which GPU (0 = first)
GPU_DEVICE_ID=0
# auto (default) or a number such as 8, 16, 32
BATCH_SIZE=auto
# Default: large-v3-turbo
WHISPER_MODEL=large-v3-turbo
```

## Multi-GPU Configuration

### Selecting GPU Device

For systems with multiple GPUs:

```bash
# Check available GPUs
nvidia-smi -L
```

`nvidia-smi -L` lists the cards by index. Configure which GPU to use:
```bash
# Use the second GPU
GPU_DEVICE_ID=1
```

### Multi-GPU Worker Scaling

For high-throughput systems with multiple GPUs, enable parallel GPU workers:

```bash
# .env configuration (GPU_SCALE_ENABLED is not the switch -- see note below)
GPU_SCALE_DEVICE_ID=2       # Which GPU to use for scaled workers
GPU_SCALE_WORKERS=4         # Number of parallel workers (if unset, follows DIAR_NATIVE_MAX_INFLIGHT, default 2)

# The --gpu-scale flag (source checkout) is what enables scaling, not an env var
./opentr.sh start dev --gpu-scale
```

**Performance**: Process several transcriptions simultaneously. Throughput rises with the worker count but not linearly; see [Multi-GPU Scaling](../configuration/multi-gpu-scaling.md#performance) for measured figures.

See [Multi-GPU Scaling](../configuration/multi-gpu-scaling.md) for detailed configuration.

## Performance Optimization

### VRAM Requirements by Model

| Model | VRAM (Transcription) | VRAM (+ Diarization) |
|-------|----------------------|----------------------|
| tiny | 1-2GB | 3-4GB |
| base | 1-2GB | 3-4GB |
| small | 2-3GB | 4-5GB |
| medium | 3-5GB | 5-7GB |
| large-v2 | 5-6GB | 7-8GB |
| large-v3-turbo (default) | 5-6GB | 7-8GB |
| large-v3 | 5-6GB | 7-8GB |

:::tip[Recommended Settings]
- **8GB GPU**: `large-v3-turbo` (the default), single worker
- **12GB GPU**: `large-v3-turbo`, 2-3 parallel workers
- **24GB+ GPU**: `large-v3-turbo`, 4-6 parallel workers
:::

### Batch Size Tuning

Larger batch sizes increase throughput but require more VRAM:

```bash
# Conservative (6GB+ GPU)
BATCH_SIZE=8

# Balanced (12GB+ GPU)
BATCH_SIZE=16

# Aggressive (24GB+ GPU)
BATCH_SIZE=32

# Auto-detect (recommended)
BATCH_SIZE=auto
```

### Compute Type Selection

| Compute Type | Precision | Speed | VRAM | Quality |
|--------------|-----------|-------|------|---------|
| float32 | Full | Slow | High | Best |
| float16 | Half | Fast | Medium | Excellent |
| int8 | Quantized | Fastest | Low | Good |

**Recommendation**: `float16` for best balance (default on modern GPUs)

## Monitoring GPU Usage

### Real-Time Monitoring

```bash
# Watch GPU usage continuously
watch -n 1 nvidia-smi
```

### Check GPU Memory During Transcription

```bash
# Monitor specific GPU
nvidia-smi -i 0 -l 1

# Show only memory usage
nvidia-smi --query-gpu=memory.used,memory.total --format=csv -l 1
```

### Docker Container GPU Stats

```bash
# Check GPU usage by container
docker stats opentranscribe-celery-worker
```

## Troubleshooting

### GPU Not Detected

**Symptom**: OpenTranscribe falls back to CPU mode

**Check**:
```bash
# 1. Verify NVIDIA driver
nvidia-smi

# 2. Check Docker GPU access
docker run --rm --gpus all nvidia/cuda:12.8.0-base-ubuntu24.04 nvidia-smi

# 3. Check OpenTranscribe logs
./opentranscribe.sh logs celery-worker | grep -i cuda
```

**Solutions**:
- Reinstall NVIDIA drivers
- Install NVIDIA Container Toolkit
- Restart Docker daemon: `sudo systemctl restart docker`
- Check `./opentranscribe.sh compose-files` lists `docker-compose.gpu.yml` and that `FORCE_CPU_MODE` in `.env` is not `true`

### Out of Memory Errors

**Symptom**: `CUDA out of memory` errors in logs

**Solutions**:
1. Reduce batch size:
   ```bash
   BATCH_SIZE=8  # or smaller
   ```

2. Use smaller model:
   ```bash
   WHISPER_MODEL=medium  # instead of large-v3
   ```

3. Reduce concurrent workers (multi-GPU scaling):
   ```bash
   GPU_SCALE_WORKERS=2  # instead of 4
   ```

4. Close other GPU applications

### Slow Performance Despite GPU

**Check GPU utilization**:
```bash
nvidia-smi
```

If GPU utilization is low (less than 50%):

1. **Check compute type**:
   ```bash
   COMPUTE_TYPE=float16  # not float32
   ```

2. **Increase batch size**:
   ```bash
   BATCH_SIZE=16  # or higher
   ```

3. **Verify CUDA version**:
   ```bash
   nvidia-smi | grep "CUDA Version"
   # The backend image is built on CUDA 12.8 libraries; a driver that reports
   # CUDA 12.x or newer is expected
   ```

### Mixed GPU/CPU Mode

If the model does not fit the card, OpenTranscribe switches automatically to hybrid mode (transcription on CPU, speaker detection on GPU). See [Performance Tuning](../operations/performance-tuning.md#hybrid-mode).

## Verification

### Test GPU Transcription

1. Start OpenTranscribe:
   ```bash
   ./opentranscribe.sh start
   ```

2. Upload a test file

3. Check logs for GPU usage:
   ```bash
   ./opentranscribe.sh logs celery-worker | grep -i "cuda\|gpu"
   ```

Success indicators:
- The worker log contains `CUDA available with N device(s)` (not `Using CPU (no GPU acceleration available)`)
- `nvidia-smi` shows memory in use by the worker while a file is transcribing

### Performance Benchmark

Upload a 1-hour audio file and measure processing time:

- **Expected with GPU**: roughly 1.5 minutes (about 40x realtime) on a high-end card with `large-v3-turbo`
- **Expected with CPU**: 45-90 minutes (0.7-1.3x realtime)

If GPU performance is significantly slower, review optimization settings.

## Next Steps

- [Docker Compose Installation](./docker-compose.md) - Complete installation
- [Hardware Requirements](./hardware-requirements.md) - Optimize hardware
- [Multi-GPU Scaling](../configuration/multi-gpu-scaling.md) - Scale throughput
- [Environment Variables](../configuration/environment-variables.md) - Fine-tune settings
