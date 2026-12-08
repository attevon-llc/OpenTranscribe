---
---

# Worker Scaling (`--gpu-scale`)

Transcription and speaker detection run in the engine (`ot-engine`), not in the Celery workers.
The `--gpu-scale` overlay runs one more worker container, `celery-worker-gpu-scaled`, that hands
**several files to the engine at once**. It is a way to keep the engine busy with a queue of
uploads, not a way to add GPUs: the workers reserve no GPU, and the card the engine uses is
`ENGINE_GPU_DEVICE_ID` (default `GPU_DEVICE_ID`; see [Engine](../operations/engine-preview.md)).

## When to use

- Batch processing many files, or many people uploading at the same time.
- A card with room for more than the default number of jobs in flight.

The engine admits work against its own VRAM budget and refuses or queues what does not fit, so more
workers only help while the engine has spare capacity.

## Configuration

:::warning[`GPU_SCALE_ENABLED` does not enable scaling]
Scaling is turned on **only** by the `--gpu-scale` flag below. No compose file or startup script
reads `GPU_SCALE_ENABLED`; it is consulted only by the admin GPU panel (`tasks/utility.py`) to pick
which card to report. Leave it out of `.env`.
:::

```bash
# Number of files the scaled worker hands the engine at once. Unset, it follows
# OT_ENGINE_MAX_INFLIGHT (default 2), so the two agree without any setting.
GPU_SCALE_WORKERS=4

# Keep the default worker running beside the scaled one (1) or replace it (0).
# (.env.example ships 1; the compose default when unset is 0)
GPU_SCALE_DEFAULT_WORKER=1

# Only names the card the admin GPU panel reports in --gpu-scale mode (default 2).
GPU_SCALE_DEVICE_ID=2
```

If you raise `GPU_SCALE_WORKERS`, raise the engine's admission limits (its `[admission]`
configuration) to match. Jobs above the engine's limits wait inside the engine, with no limit on
the worker side. `GPU_SCALE_POOL` and `GPU_SCALE_MAX_TASKS` (default `threads` and 500) are
advanced worker-pool settings.

Start with scaling:

```bash
./opentr.sh start dev --gpu-scale
./opentr.sh start prod --gpu-scale

# Per run, instead of GPU_SCALE_DEFAULT_WORKER in .env (applied after .env)
./opentr.sh start dev --gpu-scale --gpu-scale-default-worker 0
```

## Throughput

The worker count does not change how fast the engine processes one file. Figures for the engine
are in [Hardware requirements](../installation/hardware-requirements.md#recommended-configuration);
the figures this page used to quote were measured on the Python pipeline of 0.6.x and do not apply.

## Monitoring

```bash
watch -n 1 nvidia-smi                          # the engine's memory on its card
./opentr.sh logs celery-worker-gpu-scaled      # the scaled worker
./opentr.sh logs ot-engine                     # admission and refusals
# Queue: http://localhost:5175/flower (or /flower/ behind NGINX)
```

## Next steps

- [Engine](../operations/engine-preview.md)
- [GPU Setup](../installation/gpu-setup.md)
- [Environment Variables](./environment-variables.md)
- [Deployment Configuration](../operations/deployment-configuration.md)
