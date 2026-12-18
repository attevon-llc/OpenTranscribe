# utils: GPU device selection

Detail moved out of `backend/app/utils/CLAUDE.md`. The backend installs no Python ML runtime
(the engine owns every card); the compose and Docker rules below still bind any service that
reserves a GPU.

**Docker picks the card, not the app.** A service that computes on a GPU is reserved with
`device_ids: ['<id>']` (the engine: `ENGINE_GPU_DEVICE_ID`, see
`deploy/compose/docker-compose.engine-gpu.yml`); the NVIDIA container runtime resolves that in
nvidia-smi/PCI order and exposes it to the container as its **only** device, at ordinal 0.
Measured on this host: a container reserved `device=1` sees exactly one device, the RTX 3080 Ti
nvidia-smi calls 1. So `cuda:0` inside a container is already the operator's card.

⚠️ **Do NOT "fix" that by setting `CUDA_VISIBLE_DEVICES=$GPU_DEVICE_ID`.** Measured:
`device_ids:['1']` plus `CUDA_VISIBLE_DEVICES=1` gives `cuInit` -> 100
(`CUDA_ERROR_NO_DEVICE`) and `torch.cuda.device_count() == 0`: a GPU worker silently drops to CPU
while still reporting healthy. `scripts/release-tests/lib/env-template.sh` once wrote exactly this
into a generated `.env` every service reads; the line is now a warning comment.

**The one `count: all` reservation is `celery-cpu-worker`, and it holds no CUDA.** Its
reservation is `capabilities: [utility]` only (`deploy/compose/docker-compose.gpu.yml`): the NVIDIA
runtime mounts `nvidia-smi` and NVML for the GPU stats task and gives the process no compute
context, so it sees every card to report without being able to run on one.

**`CUDA_DEVICE_ORDER=PCI_BUS_ID` makes a host index equal a CUDA ordinal** (issue #719; set as
image ENV in `backend/Dockerfile.test`). CUDA's default `FASTEST_FIRST` does not match nvidia-smi
(measured here: nvidia-smi `0=A6000/1=RTX3080Ti/2=A6000` vs CUDA `0=A6000/1=A6000/2=RTX3080Ti`).
It must be image ENV rather than compose `environment:` because it must be set before the first
CUDA call.

**Check, never assume, which card you got:** `scripts/engine/gpu-device-order-probe.py` prints the
ordinal -> PCI bus mapping using the driver API only (no context, no VRAM, safe against cards other
work owns, unlike `torch.cuda.get_device_name()`, which opens a ~300 MiB context on every device it
touches). NVML indices are always PCI-ordered and are **not** affected by `CUDA_VISIBLE_DEVICES`.
