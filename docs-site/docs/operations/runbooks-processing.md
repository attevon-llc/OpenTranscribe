---
title: "Runbooks: processing and GPU problems"
description: "Runbooks: processing and GPU problems"
---

Part of [Operational Runbooks](./runbooks.md).

## Runbook: Stuck Transcription Tasks

**Symptoms**: Files remain in "Processing" status indefinitely. The progress bar stops updating. No new files are being processed.

**Diagnosis**:

1. Flower (`http://localhost:5175/flower`), **Active** tab: tasks running longer than expected (on a GPU transcription runs far faster than real time; figures in [Hardware requirements](../installation/hardware-requirements.md#recommended-configuration)).
2. `./opentranscribe.sh logs celery-worker` for errors.
3. `./opentranscribe.sh shell backend`, then query `MediaFile` rows whose `status == FileStatus.PROCESSING` and print `id`, `filename` and `updated_at`.

**Resolution**:

*Option A: Use the Admin Recovery Panel (recommended)*

1. Log in as an admin user
2. Open **Settings** > **File status** > **Recovery** (the **Task Health Monitor** panel)
3. The system automatically detects stuck tasks (files in processing state for longer than the configured timeout)
4. Use **Recover Stuck Tasks** to reset them to a retryable state
5. The built-in `TaskRecoveryService` will clean up partial transcript segments before retrying

*Option B: API*

`POST /api/tasks/recover-stuck-tasks` with an admin token recovers them. For cron jobs, `GET /api/files/management/stuck` lists the stuck files and `POST /api/files/management/cleanup-orphaned` recovers them (admin only; despite the name it recovers stuck files and deletes no orphans, and takes a `dry_run` flag). The interface calls neither.

*Option C: Cancel and retry individual files*

1. In the UI, click **Cancel** on the stuck file and wait for it to reach `cancelled`
2. Click **Retry** to queue it again. A retry keeps the file's own upload options (model,
   speaker counts) and is otherwise planned from the owner's current transcription and
   speaker-detection settings

**Prevention**: `TaskRecoveryService` runs on a schedule and handles most cases. A file waiting for a worker (for example workers scaled to zero) stays in "Processing" and is **not** stuck: recovery acts only on a transcription whose worker stopped heartbeating or whose queue message is gone. Thresholds: [Task Recovery](./task-recovery.md#task-recovery).

---

## Runbook: Tasks Waiting for the Engine

**Symptoms**: A file is transcribed, but search does not find it, or its speakers have no
voiceprints. The file's details (**File status** > the file > **Task details**) show a task in
the **Waiting** state with a sentence such as "Waiting for search embeddings: the engine has not
loaded it yet".

**What it means**: the part of the engine that task needs (its *role*: search embeddings, voiceprints, ...) could not serve. The task retried with growing, randomised pauses for about an hour, then stopped and recorded what it waits for. Every 10 minutes the health check asks the engine which roles are ready and re-queues waiting tasks of every ready role, 25 at a time. A task that keeps failing although its role is ready is re-queued at most three times; then it shows failed with "Stopped waiting for ..." and only a manual **Retry** runs it again.

**Diagnosis**:

1. Open **Settings** > **File status** > **Recovery**. The **Engine roles** card lists each role,
   its state (**Ready**, **Degraded**, **Unavailable**, **Engine unreachable**, **Not served**),
   the engine's reason, and how many tasks wait for it.
2. A role that is **Degraded** usually means one of its models could not load (for example
   `out_of_memory`). Read the engine's log:
   ```bash
   ./opentranscribe.sh logs ot-engine
   ```
3. **Engine unreachable** means the backend cannot reach the engine at all; check that the
   engine container is running and healthy.

**Resolution**: fix what the engine reports (free GPU memory, provision the missing model,
restart the engine). Once the role reads **Ready**, the waiting tasks are re-queued within ten
minutes; nothing else is needed.

---

## Runbook: File Refused Before Processing

**Symptoms**: A file goes to `error` right after upload or retry, without any transcription
progress. Its error message is a plain sentence about settings, for example *"This deployment has
no local speaker detection. Choose pyannote.ai or a provider that returns speakers."* or
*"pyannote.ai speaker detection needs a pyannote.ai API key. Save your key first, then choose
this option."*

**Cause**: before anything is queued, OpenTranscribe works out how the file will be processed from the owner's transcription and speaker-detection settings; a combination that cannot run on this deployment is refused then, so nothing is stuck.

**Resolution**: read the file's error message (it names what to change); have the owner fix the setting under **Settings → Transcription** or **Settings → Speaker Identification → Speaker Detection** (for example pick a cloud provider on a lite deployment, or save a pyannote.ai key); retry the file.

On a lite (cloud-only) deployment the GPU worker `celery-worker` is scaled to zero, so its logs
are empty. Cloud transcription and cloud speaker detection run in `celery-cloud-asr-worker`, and
voiceprints in `celery-cpu-worker`:

```bash
./opentranscribe.sh logs celery-cloud-asr-worker
./opentranscribe.sh logs celery-cpu-worker
```

---

## Runbook: Queue Backup / Slow Processing

**Symptoms**: New uploads queue but are not processed; Flower shows a growing number of **Reserved** or **Scheduled** tasks; processing is much slower than usual.

**Diagnosis**:

1. Queue depth in Flower, and `celery_queue_depth` (see [Monitoring](./monitoring.md)).
2. `$DC ps celery-worker` and `./opentranscribe.sh logs celery-worker`: the `gpu` worker only hands jobs to the engine and waits.
3. The engine: `./opentr.sh engine healthcheck --ready` and `./opentranscribe.sh logs ot-engine`; the card on the host with `nvidia-smi`.
4. Redis, the broker: `$DC exec redis sh -c 'redis-cli ${REDIS_PASSWORD:+-a "$REDIS_PASSWORD"} ping'` answers `PONG`.

**Resolution**:

- Clear stuck tasks first ([Stuck Transcription Tasks](#runbook-stuck-transcription-tasks)).
- If processing is just slow, add engines on more cards. This is a checkout feature; see [Multi-GPU scaling](../configuration/multi-gpu-scaling.md): set `ENGINE_GPU_DEVICE_IDS` (and optionally `GPU_SCALE_WORKERS`) in `.env`, then `./opentr.sh stop` and `./opentr.sh start prod --gpu-scale` (the flag is what enables scaling; `GPU_SCALE_ENABLED` is not the switch).
- Restart an unhealthy worker: `$DC restart celery-worker`.
- Last resort, **loses queued tasks**: `$DC exec celery-worker celery -A app.core.celery purge -f`.

**Prevention**: monitor queue depth, scale engines to the throughput you need, and alert on depth thresholds.

---

## Runbook: GPU Out of Memory (OOM)

**Symptoms**: Jobs fail with a `RESOURCE_EXHAUSTED` error from the engine (with `device_bytes` figures in the engine log), or the engine container restarts or is killed by the OOM killer. The engine, not the Celery worker, owns the card: it refuses a job that cannot fit before it decodes, and evicts idle models to make room.

**Diagnosis**:

1. `./opentranscribe.sh logs ot-engine | grep -i "RESOURCE_EXHAUSTED\|out of memory\|evict"`.
2. `nvidia-smi` on the host: other processes holding the card shrink the engine's budget (it samples NVML and takes what others hold off its VRAM budget).
3. `./opentranscribe.sh status` for other services sharing the card.

**Resolution**:

1. **Free the card** of other programs, or reserve more for a bursty neighbour with `ENGINE_RESERVED_EXTERNAL_MB`.
2. **Reduce parallel jobs**: lower `OT_ENGINE_MAX_INFLIGHT` (and `GPU_SCALE_WORKERS` with `--gpu-scale`).
3. **Use a smaller model** in **Settings → Transcription** (`large-v3-turbo` needs far less than `large-v3`; it does not support translation), or a light class on a small card ([Engine](./engine-preview.md#classes-a-4-gb-budget-and-the-light-whisper-models)); the lowered-budget figures are in [Performance tuning](./performance-tuning.md#what-the-engine-decides-for-you).
4. **Pin the engine to another card** with `ENGINE_GPU_DEVICE_ID` in `.env` or `--gpu-device N` on a checkout's `./opentr.sh start`. Exporting `GPU_DEVICE_ID` in your shell does not work, because `.env` is read after it (`opentr.sh` warns).
5. If memory grows over time, restart the engine with `$DC restart ot-engine` and report it.

**Prevention**: keep other GPU workloads off the engine's card, and use `large-v3-turbo` on cards under 10 GB.
