---
title: Operational Runbooks
description: Step-by-step procedures for common production scenarios
---

This page provides step-by-step procedures for diagnosing and resolving common production issues in OpenTranscribe.

:::info[Which script and which compose command?]
The commands lead with the script of an **installed** deployment, `./opentranscribe.sh`
(`start`, `stop`, `restart`, `status`, `logs [service]`, `shell [service]`, `backup`, `restore`,
`health`). From a **git checkout** use `./opentr.sh` for the same jobs (`./opentr.sh logs backend`,
`./opentr.sh restart-backend`). Never run a bare `docker compose` in either: it misses the overlay
files your stack was started with and can attach to a different database or storage volume.

When a runbook needs a Docker Compose command with no script wrapper (`exec`, `ps`, a restart of one
service), run it against the files your stack uses:

```bash
DC="docker compose $(./opentranscribe.sh compose-files 2>/dev/null)"
$DC ps
```

In a checkout, `./opentr.sh restart-backend --only <service>` replaces `$DC restart <service>`, and
`./opentr.sh shell <service>` replaces `$DC exec <service> ...`.

`restart` of one service does **not** re-read `.env`: Docker Compose fixes a container's
environment when it is created (see the `docker compose restart` reference). After you change `.env`,
use `./opentranscribe.sh restart` (it takes the stack down and up again, so containers are
recreated), or `./opentr.sh stop` then `./opentr.sh start dev|prod` in a checkout.
:::

---

## Runbook: Stuck Transcription Tasks

**Symptoms**: Files remain in "Processing" status indefinitely. The progress bar stops updating. No new files are being processed.

**Diagnosis**:
1. Open the Flower dashboard at `http://localhost:5175/flower`
2. Check the **Active** tab for tasks that have been running longer than expected (on a GPU, transcription runs far faster than real time; see [Performance Tuning](./performance-tuning.md#benchmark-reference-v06x-baseline) for measured figures)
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
  [Task Recovery](../configuration/environment-variables.md#task-recovery)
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

## Runbook: Re-run the One-Time Thumbnail Passes

**Background**: Two thumbnail passes start a few seconds after the backend boots: the JPEG to WebP migration, and the backfill that creates thumbnails for completed videos that have none. Each pass walks the library once, at the lowest CPU-queue priority. When it reaches the end it records a done flag in `system_settings`, and later boots skip it. This happens whatever the per-file results were. A file whose thumbnail cannot be generated is tried once per pass, not on every restart.

| Pass | Done flag (`system_settings.key`) |
|---|---|
| WebP migration | `thumbnail_webp_migration_done` |
| Missing-thumbnail backfill | `thumbnail_backfill_done` |

**When to re-run**: after restoring media from a backup that has no thumbnails, or after fixing whatever made thumbnail generation fail (a codec, storage permissions).

**Resolution**: delete the flag, then restart the backend. The next boot dispatches that pass again.

```bash
$DC exec postgres psql -U postgres -d opentranscribe -c \
  "DELETE FROM system_settings WHERE key = 'thumbnail_backfill_done';"
./opentranscribe.sh restart        # checkout: ./opentr.sh restart-backend
```

The worker log shows `One-time thumbnail pass thumbnail_backfill_done complete` when the pass ends. A pass that stops on an error (for example, the database is unreachable) does not set its flag, and the next boot tries it again.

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

## Runbook: Database Connection Issues

**Symptoms**: Backend returns 500 errors. Logs show `connection refused`, `too many connections`, or `connection pool exhausted`. API requests hang or timeout.

:::note[Database user]
The commands in this runbook use the default `POSTGRES_USER=postgres` and database `opentranscribe`. Substitute your own `POSTGRES_USER` if you changed it.
:::

**Diagnosis**:
1. Check if PostgreSQL is running:
   ```bash
   $DC ps postgres
   ```
2. Test database connectivity:
   ```bash
   $DC exec postgres pg_isready -U postgres
   ```
3. Check current connection count against the budget (`PG_MAX_CONNECTIONS` minus 3 reserved slots,
   197 by default):
   ```bash
   $DC exec postgres psql -U postgres -c \
     "SELECT count(*) FROM pg_stat_activity;"
   ```
4. Check backend logs for connection errors:
   ```bash
   ./opentranscribe.sh logs backend | grep -i "connection\|pool\|database"
   ```

**Resolution**:

*If PostgreSQL is down:*

```bash
$DC restart postgres
# Wait for it to become healthy
$DC exec postgres pg_isready -U postgres
# Then restart the backend to re-establish connections
$DC restart backend
```

*If the connection pool is exhausted (requests answer `503 server_busy` after waiting
`DB_POOL_TIMEOUT_SECONDS`):*

Do not raise `DB_POOL_SIZE` or `DB_MAX_OVERFLOW` first. The pools are sized so that
`UVICORN_WORKERS x (DB_POOL_SIZE + DB_MAX_OVERFLOW + 1)` plus the workers' connections stay under
`PG_MAX_CONNECTIONS - 3`; a bigger pool per process pushes the total over that limit and the last
process to connect fails with `too many clients already`.

1. Compare the count from the diagnosis with the budget. If it is close to the limit, raise
   `PG_MAX_CONNECTIONS` in `.env` (about 30 more per extra API worker) and recreate the stack with
   `./opentranscribe.sh restart`.
2. If it is far below the limit, the cause is slow work holding connections or a leak: see the next
   case, and the sizing rules in
   [Scaling and sizing](./scaling-and-sizing.md#3-size-the-database-connection-budget).

*If connections are leaking (count keeps growing):*

1. Kill idle connections:
   ```bash
   $DC exec postgres psql -U postgres -c \
     "SELECT pg_terminate_backend(pid)
      FROM pg_stat_activity
      WHERE state = 'idle'
      AND query_start < now() - interval '10 minutes';"
   ```
2. Restart the backend to get fresh connections:
   ```bash
   $DC restart backend
   ```

**Prevention**:
- Monitor active connection count against the budget (see [Monitoring](./monitoring.md))
- Keep `PG_MAX_CONNECTIONS` ahead of any worker or concurrency increase, as described in
  [Scaling and sizing](./scaling-and-sizing.md)

---

## Runbook: OpenSearch Index Corruption

**Symptoms**: Search returns no results or incomplete results. Admin panel shows index health as "red" or "yellow". Logs show `index_not_found_exception` or shard allocation errors.

**Diagnosis**:
1. Check cluster health:
   ```bash
   curl -s http://localhost:5180/_cluster/health | python3 -m json.tool
   ```
2. Check index status:
   ```bash
   curl -s http://localhost:5180/_cat/indices?v
   ```
3. Check for unassigned shards:
   ```bash
   curl -s http://localhost:5180/_cat/shards?v | grep UNASSIGNED
   ```
4. Check the speaker alias:
   ```bash
   curl -s http://localhost:5180/_cat/aliases?v
   ```

**Resolution**:

*For missing or corrupt transcription index:*

1. Trigger a full reindex from the settings UI:
   - Open **Settings** > **Data & Storage** > **Search & Indexing**
   - Check **Index Health**, and use **Repair Indices** for a red index
   - Click **Re-index All Transcripts**
   - This rebuilds the search index from the database (source of truth)

2. Or via API:
   ```bash
   curl -X POST http://localhost:5174/api/search/reindex \
     -H "Authorization: Bearer <admin-access-token>"
   ```

*For unassigned shards:*

```bash
# Retry shard allocation
curl -X POST http://localhost:5180/_cluster/reroute?retry_failed=true

# If single-node, ensure replica count is 0
curl -X PUT http://localhost:5180/_settings -H 'Content-Type: application/json' -d '
{
  "index.number_of_replicas": 0
}'
```

*For corrupt speaker index:*

The speaker index uses an alias-based architecture (`speakers` alias pointing to `speakers_v3` or `speakers_v4`).

:::danger[The speaker indices are the only copy of your voiceprints]
Unlike the transcript indices, the `speakers_v*` indices cannot be rebuilt from PostgreSQL, which stores no embedding vectors. Deleting one destroys the speaker embeddings unless a `*.voiceprints.ndjson` backup artifact exists (see [Backup & Restore](./backup-restore.md)). Take `./opentranscribe.sh backup` first, then try **Settings** > **Data & Storage** > **Search & Indexing** > **Repair Indices**, which tries close/reopen and force merge before any rebuild. Only delete an index you have an artifact for.
:::

If a rebuild is unavoidable:

```bash
# Check which index the alias points to
curl -s http://localhost:5180/_cat/aliases/speakers?v

# Delete the corrupt index
curl -X DELETE http://localhost:5180/speakers_v3

# Restart the backend - it will recreate indices on startup
$DC restart backend
```

**Prevention**:
- Run OpenSearch on reliable storage (avoid network-mounted volumes for production)
- Monitor cluster health regularly
- Keep regular database backups (the database is the source of truth, not OpenSearch)

---

## Runbook: Full Disk Space

**Symptoms**: Uploads fail. Container logs show `No space left on device`. Docker commands fail. Services crash and cannot restart.

**Diagnosis**:
1. Check overall disk usage:
   ```bash
   df -h /
   ```
2. Check Docker disk usage:
   ```bash
   docker system df
   ```
3. Check large directories:
   ```bash
   du -sh /var/lib/docker/*
   du -sh ./models/*
   du -sh ./backups/*
   ```

**Resolution**:

*Step 1: Clean Docker resources*

```bash
# Remove unused containers, networks, and dangling images
docker system prune -f

# Do NOT run `docker volume prune` here: it deletes every volume no running
# container uses, which includes the data volumes of a stopped OpenTranscribe
# stack (and of any other project on a shared Docker host).

# Remove old images
docker image prune -a -f --filter "until=168h"
```

*Step 2: Clean temporary files*

```bash
# Clean backend temp files
$DC exec backend rm -rf /tmp/yt-dlp-*

# Check the object store for orphaned files
# (files in storage but not referenced in the database)
```

*Step 3: Archive old backups*

```bash
# List backups sorted by size
ls -lhS backups/

# Remove backups older than 30 days (a dump and its .voiceprints.ndjson share the prefix;
# delete them together, never one without the other)
find backups/ -name "opentranscribe_backup_*" -mtime +30 -delete
```

*Step 4: Move model cache to larger disk*

```bash
# In .env, change MODEL_CACHE_DIR to a path on a larger disk
MODEL_CACHE_DIR=/mnt/large-disk/opentranscribe-models

# Fix permissions and restart
./scripts/ops/fix-model-permissions.sh
./opentranscribe.sh restart
```

**Prevention**:
- Monitor disk usage with alerts at 80% and 90% thresholds
- Set up automated backup rotation
- Use a separate volume for Docker storage and model cache
- Periodically run `docker system prune`

---

## Runbook: Service Won't Start

**Symptoms**: Running `./opentranscribe.sh start` fails. One or more containers exit immediately or enter a restart loop. The frontend or backend is unreachable.

**Diagnosis**:
1. Check which services are failing:
   ```bash
   ./opentranscribe.sh status
   $DC ps -a
   ```
2. Check logs for the failing service. A service that waits for `migrate` never starts when the
   migration fails, so read `migrate` first:
   ```bash
   ./opentranscribe.sh logs migrate
   ./opentranscribe.sh logs backend
   ./opentranscribe.sh logs frontend
   ./opentranscribe.sh logs postgres
   ```
3. Check for port conflicts:
   ```bash
   # Check if ports are already in use
   ss -tlnp | grep -E '5173|5174|5175|5179|5180'
   ```
4. Verify the `.env` file exists and is valid:
   ```bash
   # Check for syntax errors (no spaces around =, no missing quotes)
   cat .env | grep -n "= \|^ \|^\t"
   ```
5. Check Docker daemon is running:
   ```bash
   docker info
   ```

**Resolution**:

*If a port is in use:*

```bash
# Find what is using the port
lsof -i:5174

# If it's another OpenTranscribe stack (including a --fresh deployment), stop
# it properly instead of killing the PID directly:
./opentranscribe.sh stop
# (checkout: ./opentr.sh stop, or for a --fresh deployment ./opentr.sh stop --fresh <name>)
# Never `kill`/`kill -9` a container process directly -- a SIGKILL mid-task
# can wedge a CUDA context and require a machine restart to recover the GPU.

# Or change the port in .env
BACKEND_PORT=5184
```

*If the backend fails on startup (missing env var, refused setting):*

```bash
# Check the specific error in logs
./opentranscribe.sh logs backend | tail -50

# Common fix: ensure .env has all required variables
diff .env .env.example
```

*If containers keep restarting:*

```bash
# Check exit codes
$DC ps -a

# Check for resource constraints
docker stats --no-stream
```

*If Docker daemon issues:*

```bash
sudo systemctl restart docker
./opentranscribe.sh restart
```

**Prevention**:
- Keep `.env` in sync with `.env.example` when upgrading
- Test configuration changes in development before production
- Use `./opentranscribe.sh status` after starting to verify all services are healthy

---

---

## Runbook: Rolling back past self-service erasure

**When**: you are rolling the application back to a release before self-service account erasure,
or downgrading the migration that added it (`v455`).

**Why it matters**: older code ignores the new ledger columns and treats a waiting self-service
request as an ordinary deferred erasure, so it would erase the account **early**.

1. Turn the feature off: switch off **Self-service account erasure** in
   **Settings > Privacy & Redaction** (super administrator), or `PUT /api/admin/self-erasure` with `{"enabled": false}`.
   New requests are refused (404).
2. List the open requests (ledger entries with `status = deferred` and `deferred_reason =
   grace_period`) and either let them run or ask the people to cancel from **Settings > Profile & Security**.
3. Only when none are open, downgrade. The downgrade **refuses** while any request is open, and
   deletes cancelled requests (their status does not exist in the old schema).
4. Then roll the code back.

Worst-case execution lag after a waiting period ends is one reconciliation pass (daily by default).

---

## Runbook: Failed Database Migration

**Symptoms**: The stack does not come up after an update, the `migrate` container exits with a
non-zero code, or the backend never starts. Logs show `alembic.util.exc.CommandError`,
`Can't locate revision`, or `Target database is not up to date`. In the shipped production, lite and
offline files the backend does not migrate itself: the one-shot `migrate` service
(`python -m app.startup.migrate`) does, and `backend` and the workers wait for it to exit
successfully. See [How migrations run](./upgrading.md#how-migrations-run).

**Diagnosis**:
1. Read the migration step's log. Its exit code says what happened: `1` a migration failed, `3`
   another session held the migration lock past `MIGRATION_LOCK_TIMEOUT_S`, `4` the database did not
   accept connections:
   ```bash
   ./opentranscribe.sh logs migrate
   $DC ps -a migrate
   ```
2. Check the current database revision:
   ```bash
   ./opentranscribe.sh shell backend
   alembic current
   ```
3. Check migration history:
   ```bash
   alembic history --verbose
   ```

**Resolution**:

*If the database has no Alembic stamp (fresh or legacy database):*

The migration runner detects this itself and stamps the database. If it fails:
```bash
./opentranscribe.sh shell backend
# Stamp the database at the appropriate version
alembic stamp <current_version>
# Then upgrade
alembic upgrade head
```

*If a migration partially applied (some columns exist, some don't):*

1. Check what was applied:
   ```bash
   ./opentranscribe.sh shell postgres
   psql -U postgres -d opentranscribe -c "\d+ <table_name>"
   ```
2. Manually complete the migration or stamp past it:
   ```bash
   ./opentranscribe.sh shell backend
   # If the schema is correct but stamp is wrong
   alembic stamp <target_revision>
   ```

*If you need to rollback a migration:*

```bash
./opentranscribe.sh shell backend
# Downgrade one revision
alembic downgrade -1

# Or downgrade to a specific revision
alembic downgrade <revision_id>
```

After fixing the cause, run `./opentranscribe.sh start` again: it re-runs the `migrate` step before
the backend starts.

*Nuclear option (development checkouts only -- destroys all data):*

```bash
./opentr.sh reset dev
```

**Prevention**:
- Always use idempotent SQL in migrations (`IF NOT EXISTS`, `IF EXISTS`)
- Test migrations on a throwaway stack (`./opentr.sh start dev --fresh <name>` in a checkout) before deploying
- Back up the database before applying new migrations in production:
  ```bash
  ./opentranscribe.sh backup
  ```

---

## Runbook: High Memory Usage

**Symptoms**: System becomes sluggish. Docker containers are killed by the OOM killer. `docker stats` shows high memory consumption. Swap usage is high.

**Diagnosis**:
1. Check per-container memory usage:
   ```bash
   docker stats --no-stream --format "table {{.Name}}\t{{.MemUsage}}\t{{.MemPerc}}"
   ```
2. Identify the largest consumer:
   ```bash
   docker stats --no-stream --format "{{.Name}}\t{{.MemUsage}}" | sort -k2 -h
   ```
3. Check host system memory:
   ```bash
   free -h
   ```

**Resolution**:

*If OpenSearch is consuming too much memory:*

OpenSearch defaults can be aggressive. Reduce the JVM heap:
```bash
# In docker-compose.yml or .env:
OPENSEARCH_JAVA_OPTS=-Xms1g -Xmx1g  # Default is 4g
```

1 GB is the measured floor for the default embedding model — below it a model reports
`DEPLOY: COMPLETED` and then fails to produce an embedding. See
[Performance Tuning](./performance-tuning.md#opensearch-heap-what-it-is-actually-for).
Restart OpenSearch after changing.

*If the Celery worker is consuming too much:*

This is usually due to model loading. Each model stays in memory:
```bash
# Restart the worker to free memory
$DC restart celery-worker
```

*If PostgreSQL is consuming too much:*

Reduce shared buffers:
```bash
# In .env, then restart postgres:
PG_SHARED_BUFFERS=256MB  # This is already the default; lower it only on very small hosts
```

*Set container memory limits:*

Add limits in `docker-compose.yml`:
```yaml
services:
  backend:
    deploy:
      resources:
        limits:
          memory: 2G
  opensearch:
    deploy:
      resources:
        limits:
          memory: 2G
```

**Prevention**:
- Set memory limits on all containers
- Monitor memory usage trends over time
- Size your server appropriately (see the hardware table in [Production Deployment](./production-deployment.md#hardware-verification))

---

## Runbook: Credential Rotation

**Symptoms**: Planned maintenance -- you need to rotate credentials for security compliance or after a suspected compromise.

**Diagnosis**: Not applicable (proactive maintenance).

**Resolution**:

Every service reads `.env` through `env_file` and keeps what it read when its container was created,
so a changed credential only reaches a service when its container is **recreated**. Services that hold
each credential, from the compose files (`docker-compose.yml` and its overlays):

| Credential | Services that hold it |
|---|---|
| `POSTGRES_PASSWORD` | `postgres` (first initialisation only), `migrate`, `backend`, every Celery service (`celery-worker`, `celery-download-worker`, `celery-cpu-worker`, `celery-redaction`, `celery-cloud-asr-worker`, `celery-nlp-worker`, `celery-embedding-worker`, `celery-beat`, and the GPU-split and GPU-scale workers when you run them), and `postgres-exporter` with the monitoring overlay |
| `POSTGRES_APP_PASSWORD` (database role split) | `migrate` and every service above except `postgres`; they connect as that role and have `POSTGRES_PASSWORD` blanked |
| `REDIS_PASSWORD` | `redis`, `backend`, every Celery service, `flower` (its broker URL), and the redis exporter with the monitoring overlay |
| `JWT_SECRET_KEY` | `backend`, and every Celery service (they load the same settings) |
| `FLOWER_PASSWORD` | `flower`, the `frontend` (it writes the login header nginx sends to Flower), and, with HTTPS, the `nginx` service that builds the same header |

Because that is nearly every container, rotate by recreating the whole stack with
`./opentranscribe.sh restart` (checkout: `./opentr.sh stop`, then `./opentr.sh start dev|prod`).
Restarting only `backend` and `celery-worker` leaves the other workers, `celery-beat` and `flower`
on the old credential and failing. Plan a short outage: the stack is down for the length of a restart.

### Rotate Database Password

1. Back up the database first:
   ```bash
   ./opentranscribe.sh backup
   ```
2. Update the password in PostgreSQL (`POSTGRES_PASSWORD` only sets it when the data volume is first
   created, so changing `.env` alone does not change the database):
   ```bash
   $DC exec postgres psql -U postgres -c \
     "ALTER USER postgres WITH PASSWORD 'new_secure_password';"
   ```
   From here the running services fail to connect until step 4.
3. Update `.env` (`DATABASE_URL` is empty by default and assembled from `POSTGRES_*`; only edit it if you set it explicitly):
   ```bash
   POSTGRES_PASSWORD=new_secure_password
   ```
4. Recreate the stack so every service in the table above reads it:
   ```bash
   ./opentranscribe.sh restart
   ```

With the database role split (`POSTGRES_APP_USER`, see [Audit integrity](./audit-integrity.md)), the
long-running services use `POSTGRES_APP_PASSWORD`. Change that line in `.env` and recreate the
stack: the `migrate` step sets the role's password to that value when OpenTranscribe provisions the
role (`POSTGRES_APP_ROLE_PROVISION=true`, the default). Rotate `POSTGRES_PASSWORD` (the owner) as
above; only `postgres` and `migrate` use it.

### Rotate Object Store Keys

The bundled object store (Silo, see [Object storage](./object-storage.md)) keeps the `MINIO_*` names.

1. Update `.env` (the store reads the root credentials at start-up):
   ```bash
   MINIO_ROOT_USER=NEW_ACCESS_KEY
   MINIO_ROOT_PASSWORD=NEW_SECRET_KEY
   ```
2. Recreate the stack so the store and every service that talks to it pick up the new values:
   ```bash
   ./opentranscribe.sh restart
   ```
   This does not touch `MINIO_KMS_SECRET_KEY`, the at-rest encryption key; changing that one would make existing encrypted objects unreadable.

### Rotate JWT Secret

1. Update `.env`:
   ```bash
   JWT_SECRET_KEY=$(openssl rand -hex 32)
   ```
2. Recreate the stack (`./opentranscribe.sh restart`). The backend validates tokens, and the workers
   load the same setting, so recreating only the backend would leave two values in use.
3. **Note**: All existing user sessions will be invalidated. Users will need to log in again.

### Rotate LLM API Keys

1. Generate a new key from your LLM provider's dashboard
2. Update it in the app: **Settings** > **LLM Provider Configuration** (provider keys are stored encrypted in the database)
3. For a self-hosted vLLM server configured through `.env`, update `VLLM_API_KEY` there and recreate the stack (`./opentranscribe.sh restart`); `backend` and `celery-nlp-worker` read it.

### Rotate Redis Password

1. Update `.env`:
   ```bash
   REDIS_PASSWORD=new_redis_password
   ```
   (The broker and result-backend URLs are built from `REDIS_PASSWORD`; only edit `REDIS_URL` or `CELERY_BROKER_URL` if you set them explicitly.)
2. Recreate the stack so Redis starts with the new `--requirepass` and every service in the table above reconnects with it:
   ```bash
   ./opentranscribe.sh restart
   ```

### Rotate the Flower Password

Set a new `FLOWER_PASSWORD` in `.env` (production refuses a default or empty value) and recreate the
stack. `flower` and `frontend` (and `nginx` when HTTPS is set up) must agree, or `/flower/` answers 401.

### Do not rotate `ENCRYPTION_KEY`

`ENCRYPTION_KEY` decrypts every secret stored in the database (provider API keys, MFA secrets, backup and watch-source credentials). Changing it makes them permanently undecryptable; there is no re-encryption step. A secret that can no longer be decrypted is reported, not skipped: the API answers `409` with code `stored_value_unreadable`, and you re-enter that credential in its settings page. Keep it, and keep a copy with your backups (see [Backup Completeness Audit](./backup-audit.md#configuration-and-secrets)).

**Prevention**:
- Rotate credentials on a regular schedule (e.g., every 90 days)
- Use strong, randomly generated passwords (`openssl rand -hex 32`)
- Document credential rotation dates
- Never commit credentials to version control

---

## Runbook: Model Re-Download

**Symptoms**: AI models are corrupted, producing garbled output, or you need to switch to a different model version. Or you want to force a fresh download after a failed partial download.

**Diagnosis**:
1. Check current model cache:
   ```bash
   ls -la ${MODEL_CACHE_DIR:-./models}/engine/
   ./opentr.sh engine models status      # source checkout: verified | stale | unverified | failed per set
   ```
2. Check for incomplete downloads (very small files, lock files):
   ```bash
   find ${MODEL_CACHE_DIR:-./models} -name "*.lock" -o -name "*.incomplete"
   ```

**Resolution**:

*Re-download a specific model type:*

```bash
# Re-pull one engine model set (refuses a file that differs from its pinned sha256)
./opentr.sh engine models pull --set diar && ./opentr.sh engine models verify --set diar

# Clear all of the engine's models (ENGINE_MODELS_DIR if set); the engine is not ready and
# jobs fail until they are provisioned again with ./scripts/ops/download-models.sh
rm -rf ${MODEL_CACHE_DIR:-./models}/engine/

# Clear sentence transformer models
rm -rf ${MODEL_CACHE_DIR:-./models}/sentence-transformers/

```

*Re-download all models:*

```bash
# Stop services
./opentranscribe.sh stop

# Clear the entire model cache
rm -rf ${MODEL_CACHE_DIR:-./models}/*

# Fix permissions
./scripts/ops/fix-model-permissions.sh

# Provision the engine's models again, then restart (the engine is not ready without them)
./opentranscribe.sh download-models
./opentranscribe.sh start
```

*Pre-download models for offline deployment:*

```bash
./opentranscribe.sh download-models
```

**Prevention**:
- Verify model downloads completed successfully after first startup
- Use stable network connections for initial model downloads
- For air-gapped environments, pre-download models on an internet-connected machine and transfer via `rsync`

---

## Runbook: WebSocket Connection Issues

**Symptoms**: The UI does not update in real-time after uploading files. Progress bars do not animate. Transcription completes but the UI still shows "Processing". Browser console shows WebSocket errors.

**Diagnosis**:
1. Check browser developer console (F12) for WebSocket errors:
   - Look for `WebSocket connection to 'ws://...' failed`
   - Look for `ERR_CONNECTION_REFUSED` or `403 Forbidden`
2. Verify the backend WebSocket endpoint is reachable:
   ```bash
   # Test with wscat (install: npm install -g wscat)
   wscat -c ws://localhost:5174/api/ws
   ```
3. Check backend logs for WebSocket errors:
   ```bash
   ./opentranscribe.sh logs backend | grep -i "websocket\|ws\|upgrade"
   ```
4. If using NGINX (production), check NGINX logs:
   ```bash
   ./opentranscribe.sh logs nginx | grep -i "websocket\|upgrade"
   ```

**Resolution**:

*If running in development (no NGINX):*

1. Verify the backend is running and healthy:
   ```bash
   curl http://localhost:5174/health/ready
   ```
2. Restart the backend:
   ```bash
   $DC restart backend
   ```
3. Hard-refresh the browser (`Ctrl+Shift+R`)

*If running in production (with NGINX):*

1. Verify NGINX is configured for WebSocket proxying. The configuration should include:
   ```nginx
   location /api/ws {
       proxy_pass http://backend:8080;
       proxy_http_version 1.1;
       proxy_set_header Upgrade $http_upgrade;
       proxy_set_header Connection "upgrade";
       proxy_set_header Host $host;
       proxy_read_timeout 86400;
   }
   ```
2. Check that `proxy_read_timeout` is set high enough (WebSocket connections are long-lived)
3. Restart NGINX:
   ```bash
   $DC restart nginx
   ```

*If WebSocket connects but no updates arrive:*

1. Check that the Celery worker is sending notifications:
   ```bash
   ./opentranscribe.sh logs celery-worker | grep -i "notification\|websocket\|send"
   ```
2. Check Redis pub/sub (used for WebSocket message passing):
   ```bash
   $DC exec redis sh -c 'redis-cli ${REDIS_PASSWORD:+-a "$REDIS_PASSWORD"} ping'
   ```

**Prevention**:
- In production, always use the provided NGINX configuration which includes WebSocket support
- Set `proxy_read_timeout` to at least 86400 (24 hours) for WebSocket connections
- Monitor WebSocket connection counts in production
- Test WebSocket functionality after any NGINX configuration changes
