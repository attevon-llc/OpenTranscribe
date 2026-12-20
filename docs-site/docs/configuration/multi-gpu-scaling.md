---
title: "Multi-GPU Scaling (`--gpu-scale`)"
description: "Run one engine per GPU with --gpu-scale: the cards, the queue worker and the admission limits"
---

Transcription, speaker detection and live sessions run in the engine (`ot-engine`), not in the
Celery workers. Without `--gpu-scale` the stack runs **one engine on one card**
(`ENGINE_GPU_DEVICE_ID`, default `GPU_DEVICE_ID`; see [Engine](../operations/engine-preview.md)).

`./opentr.sh start ... --gpu-scale` runs **one engine per card** you list, up to four, and a
queue worker that feeds all of them. The backend routes batch jobs and live sessions across the
engines from a shared registry, so adding a card adds an engine's worth of capacity.

## When to use

- More than one GPU the project may use, and more uploads or live sessions than one card keeps up
  with.
- A single card that should run more jobs in flight: list just that card, and raise
  `GPU_SCALE_WORKERS` with the engine's admission limits (below).

## Configuration

```bash
# The engines' cards, host indexes as nvidia-smi numbers them, at most four.
# The first runs `ot-engine`; the others run `ot-engine-b`, `ot-engine-c`, `ot-engine-d`.
# Unset: ENGINE_GPU_DEVICE_ID, then GPU_SCALE_DEVICE_ID (default 1 and 2).
ENGINE_GPU_DEVICE_IDS=1,2

# Jobs the queue worker hands to the engines at once. Unset, it is
# engines x OT_ENGINE_MAX_INFLIGHT (default 2 per engine).
#GPU_SCALE_WORKERS=4

# Keep the default worker running beside the scaled one (1) or replace it (0).
# (.env.example ships 1; the compose default when unset is 0)
GPU_SCALE_DEFAULT_WORKER=1
```

Start with scaling:

```bash
./opentr.sh start dev --gpu-scale
./opentr.sh start prod --gpu-scale
ENGINE_GPU_DEVICE_IDS=1,2 ./opentr.sh start dev --gpu-scale

# Per run, instead of GPU_SCALE_DEFAULT_WORKER in .env (applied after .env)
./opentr.sh start dev --gpu-scale --gpu-scale-default-worker 0
```

`opentr.sh` refuses the start when a listed card is in `OT_FORBIDDEN_GPUS` (default `0`), when
the list is longer than four, or when the host has no NVIDIA container runtime. Each engine
container sees only its own card and checks the card's PCI bus id against the one the launcher
read, so an engine never starts on the wrong GPU.

:::warning[`GPU_SCALE_ENABLED` does not enable scaling]
Scaling is turned on **only** by the `--gpu-scale` flag. Nothing reads `GPU_SCALE_ENABLED`;
leave it out of `.env`.
:::

### Per-engine settings

Every engine reads the same configuration (defaults, then its card's GPU profile). Each extra
engine also reads its own operator file, `ot-engine-b.toml`, `ot-engine-c.toml` or `ot-engine-d.toml` in `engine/config/slots/`; to change
one engine alone (its live slots, for example), copy that file, edit the copy and name it in
`ENGINE_GPU_B_OPERATOR_FILE` (or `_C_`, `_D_`). Keep each engine's own speaker-model tune file:
the tuning is measured per card.

The engines share the models directory (weights are read-only). In a prod stack every engine runs
the first engine's image (`OT_ENGINE_IMAGE`), so cards in one stack should be of one image family
(see [engine images](./engine-images.md#engine-images-per-gpu-family)).

## How work is routed

Each engine writes a record to Redis (`engine:<id>`) on a heartbeat: readiness, the features and
models it serves, free capacity in audio-seconds, queued jobs and free live slots. The record
expires on its own when an engine stops beating. The backend and the workers run with
`OT_ENGINE_FLEET=true` (set by the overlay) and read the registry:

- **Batch jobs** go to an engine that is ready, not draining, serves what the job needs and, if the
  job names a model, has it loaded. Among those, the one with the most free audio-seconds wins,
  then the fewest queued jobs. An engine that refuses a call as full or unavailable is passed over
  for its retry delay, and the retry lands on the next engine.
- **Live sessions** are placed per kind (NVIDIA streaming, Parakeet, Whisper): a session goes to a
  ready engine with a free slot **of that kind**, since a slot of one kind never serves another.
  The session token names the engine, and the browser connects through `/engine/<name>/v1/live`.
  The registry can be a few seconds old; when the slot is gone by connect time the engine answers
  that it is busy and the browser asks for a new session. Slot counts per kind:
  [Live capacity](../operations/live-capacity.md).
- **No registry** (Redis unreachable, or no engine registered yet) falls back to the first engine,
  `OT_ENGINE_URL`, so routing degrades to one engine rather than failing.

## Draining an engine

When an engine is stopped (`./opentr.sh stop`, or a restart), it first marks its record
`draining`, so no new job or live session is routed to it, then finishes what it holds for up to
`shutdown.drain_s` (25 s by default, below the compose stop grace period). Other engines keep
taking work. Requests about work the draining engine already holds (erasing a recording's data,
for example) still reach it.

## Throughput

Each engine processes a file as fast as it would alone; more engines raise how many files and live
sessions run at once. Figures per card are in
[Hardware requirements](../installation/hardware-requirements.md#recommended-configuration).

## Monitoring

```bash
watch -n 1 nvidia-smi                          # each engine's memory on its card
./opentr.sh logs ot-engine                     # first engine: admission and refusals
./opentr.sh logs ot-engine-b                   # second engine
./opentr.sh logs celery-worker-gpu-scaled      # the queue worker feeding them
# Queue: http://localhost:5175/flower (or /flower/ behind NGINX)
```

The admin GPU panel lists one card per engine, in engine order. Its numbers (card name, memory, utilisation, temperature) are read from each engine's own record in the fleet registry (the single engine of a default stack writes its record too; routing across engines still needs `--gpu-scale`); no backend service queries `nvidia-smi` or holds a GPU. A value a board does not report shows as "not reported", and with no engine record the panel says "Engine not reporting". With a fleet the API's `/metrics`
adds `ot_dispatch_engines{state}` (ready, not_ready, draining), `ot_fleet_free_live_slots{engine}`,
`ot_dispatch_backlog_audio_seconds` (divide by the ready engines for a per-engine backlog),
`ot_dispatch_queued_jobs{class}` and `ot_dispatch_latency_seconds`.

## Next steps

- [Engine](../operations/engine-preview.md)
- [Live capacity](../operations/live-capacity.md)
- [GPU Setup](../installation/gpu-setup.md)
- [Environment Variables](./environment-variables.md)
- [Deployment Configuration](../operations/deployment-configuration.md)
