---
title: "Runbooks: processing and GPU problems"
description: "Runbooks: processing and GPU problems"
---

Part of [Operational Runbooks](./runbooks.md).

## Runbook: Stuck Transcription Tasks

**Symptoms**: Files remain in "Processing" status indefinitely. The progress bar stops updating. No new files are being processed.

**Diagnosis**:
1. Open the Flower dashboard at `http://localhost:5175/flower`
2. Check the **Active** tab for tasks that have been running longer than expected (on a GPU, transcription runs far faster than real time; see [Hardware requirements](../installation/hardware-requirements.md#recommended-configuration) for measured figures)
3. Check the backend logs for errors:
   ```bash
   ./opentranscribe.sh logs celery-worker
   ```
4. Query the database for stuck files:
   ```bash
   ./opentranscribe.sh shell backend
   python -c "
   from app.db.base import SessionLocal
   from app.core.enums import FileStatus
   from app.models.media import MediaFile
   db = SessionLocal()
   stuck = db.query(MediaFile).filter(
       MediaFile.status == FileStatus.PROCESSING
   ).all()
   for f in stuck:
       print(f'{f.id}: {f.filename} - {f.status} (updated: {f.updated_at})')
   "
   ```

**Resolution**:

*Option A: Use the Admin Recovery Panel (recommended)*

1. Log in as an admin user
2. Open **Settings** > **File status** > **Recovery** (the **Task Health Monitor** panel)
3. The system automatically detects stuck tasks (files in processing state for longer than the configured timeout)
4. Use **Recover Stuck Tasks** to reset them to a retryable state
5. The built-in `TaskRecoveryService` will clean up partial transcript segments before retrying

*Option B: Manual recovery via API*

1. Call the admin recovery endpoint:
   ```bash
   curl -X POST http://localhost:5174/api/tasks/recover-stuck-tasks \
     -H "Authorization: Bearer <admin-access-token>"
   ```

2. For cron jobs and runbooks, `GET /api/files/management/stuck` lists the stuck files and
   `POST /api/files/management/cleanup-orphaned` recovers them (admin only; despite the name it
   recovers stuck files and does not delete orphans, and it takes a `dry_run` flag). The interface
   does not call either route.

*Option C: Cancel and retry individual files*

1. In the UI, click **Cancel** on the stuck file and wait for it to reach `cancelled`
2. Click **Retry** to queue it again. A retry keeps the file's own upload options (model,
   speaker counts) and is otherwise planned from the owner's current transcription and
   speaker-detection settings

**Prevention**:
- The `TaskRecoveryService` runs automatically on a schedule and handles most stuck task scenarios
- A file waiting for a worker (for example while GPU workers are stopped or scaled to zero) stays
  in "Processing" and is **not** a stuck task: recovery only acts on a transcription whose worker
  stopped heartbeating or whose queue message is gone
- Recovery thresholds are environment variables — see
  [Task Recovery](./task-recovery.md#task-recovery)
- Monitor the Flower dashboard regularly for long-running tasks

---

## Runbook: Tasks Waiting for the Engine

**Symptoms**: A file is transcribed, but search does not find it, or its speakers have no
voiceprints. The file's details (**File status** > the file > **Task details**) show a task in
the **Waiting** state with a sentence such as "Waiting for search embeddings: the engine has not
loaded it yet".

**What it means**: the part of the processing engine that task needs (its *role*: search
embeddings, voiceprints, ...) could not serve. The task retried on its own, with growing,
randomised pauses, for up to about an hour, and then stopped and recorded what it is waiting
for. It does not keep retrying and does not need to be retried by hand.

**What happens next, by itself**: every 10 minutes the system health check asks the engine which
roles are ready, and re-queues waiting tasks of every role that is, 25 at a time and a few
seconds apart. A task that keeps failing although its role reports ready is re-queued at most
three times; after that it shows as failed with "Stopped waiting for ..." and only a manual
**Retry** runs it again.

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

**Cause**: Before anything is queued, OpenTranscribe works out how the file will be processed
from the owner's transcription and speaker-detection settings. A combination that cannot run on
this deployment is refused at that point, so no worker is involved and there is nothing stuck to
recover.

**Resolution**:
1. Read the file's error message; it names what to change.
2. Have the file owner fix the setting under **Settings → Transcription** or **Settings → Speaker
   Identification → Speaker Detection** (for example pick a cloud provider on a lite deployment,
   or save a pyannote.ai key).
3. Retry the file.

On a lite (cloud-only) deployment the GPU worker `celery-worker` is scaled to zero, so its logs
are empty. Cloud transcription and cloud speaker detection run in `celery-cloud-asr-worker`, and
voiceprints in `celery-cpu-worker`:

```bash
./opentranscribe.sh logs celery-cloud-asr-worker
./opentranscribe.sh logs celery-cpu-worker
```

---

## Runbook: Queue Backup / Slow Processing

**Symptoms**: New uploads queue up but are not processed. Flower shows a growing number of tasks in the **Reserved** or **Scheduled** state. Processing takes much longer than usual.

**Diagnosis**:
1. Check queue depth in Flower at `http://localhost:5175/flower`
2. Check if the Celery worker is running:
   ```bash
   $DC ps celery-worker
   ```
3. Check worker logs for errors:
   ```bash
   ./opentranscribe.sh logs celery-worker
   ```
4. Check Redis connectivity (the message broker):
   ```bash
   $DC exec redis sh -c 'redis-cli ${REDIS_PASSWORD:+-a "$REDIS_PASSWORD"} ping'
   # Should respond: PONG
   ```
5. Check GPU utilization (if applicable):
   ```bash
   $DC exec celery-worker nvidia-smi
   ```

**Resolution**:

*Clear stuck tasks first:*

1. Follow the "Stuck Transcription Tasks" runbook above to clear any blocked tasks

*Scale workers if processing is just slow:*

2. For multi-GPU systems, enable GPU scaling. This is a checkout feature (`./opentr.sh`); see
   [Multi-GPU scaling](../configuration/multi-gpu-scaling.md):
   ```bash
   # In .env (GPU_SCALE_ENABLED is not the switch):
   GPU_SCALE_DEVICE_ID=2
   GPU_SCALE_WORKERS=4

   # The --gpu-scale flag on the next start is what actually enables scaling
   ./opentr.sh stop
   ./opentr.sh start prod --gpu-scale     # or: start dev --gpu-scale
   ```

*Restart the worker if it is unhealthy:*

3. Restart only the Celery worker:
   ```bash
   $DC restart celery-worker
   ```

*Flush the queue as a last resort (WARNING: loses queued tasks):*

4. Purge all pending Celery tasks:
   ```bash
   $DC exec celery-worker celery -A app.core.celery purge -f
   ```

**Prevention**:
- Monitor queue depth via Flower
- Scale GPU workers to match throughput needs
- Set up alerts on queue depth thresholds

---

## Runbook: GPU Out of Memory (OOM)

**Symptoms**: Celery worker crashes or restarts unexpectedly. Logs show `CUDA out of memory`, `RuntimeError: CUDA error: out of memory`, or the container is killed by the OOM killer.

**Diagnosis**:
1. Check worker logs for OOM errors:
   ```bash
   ./opentranscribe.sh logs celery-worker | grep -i "out of memory\|OOM\|CUDA error"
   ```
2. Check current GPU memory usage:
   ```bash
   $DC exec celery-worker nvidia-smi
   ```
3. Check if multiple workers are competing for GPU memory:
   ```bash
   ./opentranscribe.sh status
   ```

**Resolution**:

*Step 1: Reduce concurrency*

Lower the number of parallel workers to reduce simultaneous GPU memory usage:
```bash
# In .env:
GPU_SCALE_WORKERS=2  # Reduce from 4 to 2
```
Restart the worker after changing this value. (`GPU_SCALE_WORKERS` only applies with `--gpu-scale`; on a single default worker, lower `GPU_CONCURRENT_REQUESTS` instead.)

*Step 2: Use a smaller Whisper model*

Switch from `large-v3` (about 10GB VRAM) to `large-v3-turbo` (about 6GB VRAM), either in the admin UI or in `.env` (the UI wins):
```bash
# In .env:
WHISPER_MODEL=large-v3-turbo
```
Restart the worker. Note: `large-v3-turbo` does not support translation tasks.

*Step 3: Check for GPU memory leaks*

If memory usage grows over time without releasing:
```bash
# Restart the worker to free all GPU memory
$DC restart celery-worker

# Monitor memory usage over time
watch -n 5 "$DC exec celery-worker nvidia-smi"
```

*Step 4: Pin the worker to a dedicated GPU (advanced)*

Docker cannot cap GPU memory, but you can keep the worker off a card shared with other workloads
(`GPU_DEVICE_ID` in `.env`, or `--gpu-device N` on a checkout's `./opentr.sh start`; exporting
`GPU_DEVICE_ID` in your shell does not work, because `.env` is read after it, and `opentr.sh`
warns when that happens). The reservation in
`docker-compose.yml` looks like:
```yaml
deploy:
  resources:
    reservations:
      devices:
        - capabilities: [gpu]
          device_ids: ['0']
```

**Prevention**:
- Match `GPU_SCALE_WORKERS` to your GPU's VRAM capacity
- Use `large-v3-turbo` for GPUs with less than 10GB VRAM
- Monitor GPU memory with `nvidia-smi` after deployments
- Avoid running other GPU workloads on the same device

---
