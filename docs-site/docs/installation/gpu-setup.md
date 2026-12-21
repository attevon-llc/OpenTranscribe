# GPU Setup

This page covers NVIDIA GPU setup and the GPU environment variables. Commands use `./opentranscribe.sh` (installed deployments); in a source checkout use `./opentr.sh`.

## Performance

A GPU makes the engine tens of times faster than realtime; the CPU path's speed is not measured yet. A preliminary single-pass measurement on a 12 GB RTX 3080 Ti (Whisper `large-v3-turbo`, three AMI and ICSI meetings one at a time, transcription plus speaker detection plus word assignment) ran at roughly 80 to 130 times realtime, so a one-hour recording takes under a minute of processing. Treat it as an order of magnitude: your figure depends on the card, the model, the file and what else uses the card, and the numbers will be replaced by timing-grade ones.

## Prerequisites

### Supported GPUs

Any recent NVIDIA GPU works; the card lists and sizing are in [Hardware Requirements](./hardware-requirements.md).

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
sudo ubuntu-drivers autoinstall   # or: sudo apt install nvidia-driver-570

# Reboot required
sudo reboot
```

For other distributions follow NVIDIA's [driver installation guide](https://docs.nvidia.com/datacenter/tesla/driver-installation-guide/).

Verify with `nvidia-smi`; it must list your card and a driver of 570 or newer.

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

On Windows, install and run OpenTranscribe inside a WSL 2 Linux distribution (Ubuntu, for example): open its terminal and run the one-line installer there. `setup-opentranscribe.sh` stops with a "use WSL 2" message under Git Bash, MSYS2 and Cygwin. A CPU-only machine needs nothing more; for an NVIDIA GPU, continue below.

Follow NVIDIA's [CUDA on WSL guide](https://docs.nvidia.com/cuda/wsl-user-guide/). In short: install the NVIDIA driver on the **Windows host** (never inside WSL2), install Docker Desktop with the WSL2 backend and GPU support enabled, and check that `nvidia-smi` works inside the WSL2 distribution.

## OpenTranscribe GPU Configuration

### Automatic Configuration (Recommended)

The one-liner installer automatically detects and configures GPU settings:

```bash
curl -fsSL https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/master/setup-opentranscribe.sh | bash
```

The installer detects the NVIDIA GPU, tests access and writes the settings to `.env`.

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

`nvidia-smi -L` lists the cards by index; set `GPU_DEVICE_ID=1` to use the second.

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

Each engine adds its card's worth of jobs and live sessions; one file is not made faster. See [Multi-GPU Scaling](../configuration/multi-gpu-scaling.md).

## Sharing the card

The engine samples what other processes hold on its card and takes only the rest of its VRAM budget, giving it back when they exit, so a local LLM or another service can share the GPU. Idle models are evicted (background work first, live sessions last) when a new one needs room. `ENGINE_RESERVED_EXTERNAL_MB` reserves more for a neighbour that bursts faster than the sample. A job that cannot fit is refused with its reason (`RESOURCE_EXHAUSTED`, `device_bytes`) before it decodes, instead of failing midway.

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
- Check `./opentranscribe.sh compose-files` lists `deploy/compose/docker-compose.engine-gpu.yml` and that `FORCE_CPU_MODE` in `.env` is not `true`

### Out of Memory or Refused Jobs

**Symptom**: a file fails with a message that the engine could not fit the job (`RESOURCE_EXHAUSTED`), or other programs on the card hold its memory.

**Solutions**:
1. Check what else uses the card: `nvidia-smi`. Stop the other program, or move it to another GPU.
2. Reduce concurrent worker groups (multi-GPU scaling):
   ```bash
   GPU_SCALE_WORKERS=2  # instead of 4
   ```
3. Check the engine's view (source checkout): `./opentr.sh engine config print --effective` shows the budget it is using.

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

There is no hybrid mode: a card too small for Whisper is refused for transcription with the reason. See [Hardware Requirements](./hardware-requirements.md) for the floors.

## Verification

Start the stack, then check `./opentranscribe.sh status`, `./opentranscribe.sh logs ot-engine` and `nvidia-smi` (source checkout: `./opentr.sh engine healthcheck --ready`). Upload a test file; `nvidia-smi` shows memory held by `ot-engine`. If the file stays in processing, the engine log names the missing model set: run `./opentranscribe.sh download-models` (source checkout: `./scripts/ops/download-models.sh`; `./opentr.sh engine models status` shows each set).

## Next Steps

- [Docker Compose Installation](./docker-compose.md) - Complete installation
- [Hardware Requirements](./hardware-requirements.md) - Optimize hardware
- [Multi-GPU Scaling](../configuration/multi-gpu-scaling.md) - Scale throughput
- [Environment Variables](../configuration/environment-variables.md) - Fine-tune settings
