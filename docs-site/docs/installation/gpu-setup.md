# GPU Setup

This page covers NVIDIA GPU setup and the GPU environment variables. Commands use `./opentranscribe.sh` (installed deployments); in a source checkout use `./opentr.sh`.

## Performance

A GPU makes the engine tens of times faster than realtime; the CPU path runs at roughly realtime on 8 cores. A preliminary single-pass measurement on a 12 GB RTX 3080 Ti (Whisper `large-v3-turbo`, one file at a time, transcription plus speaker detection plus word assignment) ran at roughly 80 to 130 times realtime, so a one-hour recording takes under a minute of processing. Treat it as an order of magnitude: your figure depends on the card, the model, the file and what else uses the card, and the numbers will be replaced by timing-grade ones.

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

**Minimum VRAM**: 8GB for everything at full speed. The engine runs with less VRAM using smaller Whisper lanes, down to about 6.2GB; below that it refuses transcription (speaker detection alone fits in about 4GB). See [Hardware Requirements](./hardware-requirements.md).

:::warning[macOS Note]
NVIDIA GPUs are not supported on macOS (Apple deprecated CUDA support). Docker on macOS has no GPU passthrough, so use the `--lite` image with cloud providers; see [Deployment Variants](./deployment-variants.md).
:::

### Software Requirements

- **NVIDIA Driver**: 570 or newer (see [Hardware Requirements](./hardware-requirements.md))
- **CUDA Toolkit**: not needed on the host. The engine image bundles the CUDA libraries it needs (it uses the driver's CUDA, not PyTorch)
- **Docker**: with the NVIDIA Container Toolkit
- **Operating System**: Linux (best), Windows with WSL2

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
# Which GPU (0 = first); ./opentr.sh start dev --gpu-device N overrides it for one run
GPU_DEVICE_ID=0
# Default: large-v3-turbo
WHISPER_MODEL=large-v3-turbo
# true keeps a GPU host on the CPU path
# FORCE_CPU_MODE=false
```

Precision, batch size and device placement are not settings. The engine reads the card it opens, picks a profile from its name and memory (`gpu.profile = "auto"`), and leases VRAM to each model from one budget. To change the budget or a profile value, see [Engine](../operations/engine-preview.md#configuration-and-the-pending-values).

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

### Multi-GPU Scaling

Without `--gpu-scale` the engine runs on one card (`ENGINE_GPU_DEVICE_ID`). `--gpu-scale` runs
one engine per card listed in `ENGINE_GPU_DEVICE_IDS` (up to four) and a worker that feeds them:

```bash
# .env configuration (GPU_SCALE_ENABLED is not the switch)
ENGINE_GPU_DEVICE_IDS=1,2   # One engine per card (unset: ENGINE_GPU_DEVICE_ID, then GPU_SCALE_DEVICE_ID)
#GPU_SCALE_WORKERS=4        # Jobs handed to the engines at once (unset: engines x OT_ENGINE_MAX_INFLIGHT, default 2)

# The --gpu-scale flag (source checkout) is what enables scaling, not an env var
./opentr.sh start dev --gpu-scale
```

**Performance**: each engine adds its card's worth of jobs and live sessions; one file is not made faster. See [Multi-GPU Scaling](../configuration/multi-gpu-scaling.md#throughput).

See [Multi-GPU Scaling](../configuration/multi-gpu-scaling.md) for detailed configuration.

## Sharing the card

The engine samples what other processes hold on its card and takes only the rest of its VRAM budget, giving it back when they exit, so a local LLM or another service can share the GPU. Idle models are evicted (background work first, live sessions last) when a new one needs room. `ENGINE_RESERVED_EXTERNAL_MB` reserves more for a neighbour that bursts faster than the sample. A job that cannot fit is refused with its reason (`RESOURCE_EXHAUSTED`, `device_bytes`) before it decodes, instead of failing midway.

:::tip[Recommended Settings]
- **8GB GPU**: `large-v3-turbo` (the default), the default lane
- **12GB GPU**: the same, with several jobs at once
- **24GB+ GPU**: leave room beside the engine for a local LLM, or use `--gpu-scale` to run an engine on each card
:::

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
docker stats $(docker compose ps -q ot-engine)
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

# 3. Check the engine's log
./opentranscribe.sh logs ot-engine | grep -i cuda
```

**Solutions**:
- Reinstall NVIDIA drivers
- Install NVIDIA Container Toolkit
- Restart Docker daemon: `sudo systemctl restart docker`
- Check `./opentranscribe.sh compose-files` lists `docker-compose.gpu.yml` and that `FORCE_CPU_MODE` in `.env` is not `true`

### Out of Memory or Refused Jobs

**Symptom**: a file fails with a message that the engine could not fit the job (`RESOURCE_EXHAUSTED`), or other programs on the card hold its memory.

**Solutions**:
1. Check what else uses the card: `nvidia-smi`. Stop the other program, or move it to another GPU.
2. Use a smaller model:
   ```bash
   WHISPER_MODEL=medium  # instead of large-v3
   ```
3. Reduce concurrent worker groups (multi-GPU scaling):
   ```bash
   GPU_SCALE_WORKERS=2  # instead of 4
   ```
4. Check the engine's view (source checkout): `./opentr.sh engine config print --effective` shows the budget it is using.

### Slow Performance Despite GPU

**Check GPU utilization**:
```bash
nvidia-smi
```

If GPU utilization is low (less than 50%):

1. **Confirm the engine is on the GPU**: `./opentranscribe.sh logs ot-engine` shows the card it opened and its profile (source checkout: `./opentr.sh engine healthcheck --ready`). An engine without the GPU overlay runs on the CPU.
2. **Check for contention**: another process on the card, or live sessions and playback transcodes sharing it (they take lower priority than batch jobs only where a queue class says so).
3. **Check the driver**: `nvidia-smi | grep "Driver Version"` should report 570 or newer.

### Low-VRAM cards

There is no hybrid mode. A card too small for Whisper is refused for transcription with the reason, rather than switching to a CPU model; speaker detection still fits in about 4GB. See [Hardware Requirements](./hardware-requirements.md) for the measured floors.

## Verification

### Test GPU Transcription

1. Start OpenTranscribe:
   ```bash
   ./opentranscribe.sh start
   ```

2. Check the engine is ready and on the card:
   ```bash
   ./opentranscribe.sh status
   ./opentranscribe.sh logs ot-engine
   nvidia-smi
   ```
   In a source checkout, `./opentr.sh engine healthcheck --ready` is the readiness check.

3. Upload a test file. While it processes, `nvidia-smi` shows memory held by the `ot-engine` process.

If the file stays in processing, the engine is probably not ready: its log says which model set is missing; run `./scripts/download-models.sh` to provision it (source checkout: `./opentr.sh engine models status` shows each set).

## Next Steps

- [Docker Compose Installation](./docker-compose.md) - Complete installation
- [Hardware Requirements](./hardware-requirements.md) - Optimize hardware
- [Multi-GPU Scaling](../configuration/multi-gpu-scaling.md) - Scale throughput
- [Environment Variables](../configuration/environment-variables.md) - Fine-tune settings
