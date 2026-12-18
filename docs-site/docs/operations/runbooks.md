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

Runbook: Stuck Transcription Tasks, Runbook: Tasks Waiting for the Engine, Runbook: File Refused Before Processing, Runbook: Queue Backup / Slow Processing, Runbook: GPU Out of Memory (OOM): see [Runbooks: processing and GPU problems](./runbooks-processing.md).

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

Runbook: Database Connection Issues, Runbook: OpenSearch Index Corruption, Runbook: Full Disk Space, Runbook: Failed Database Migration, Runbook: High Memory Usage: see [Runbooks: database, search, disk and memory](./runbooks-data-stores.md).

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

Runbook: Credential Rotation: see [Rotate credentials and secrets](./credential-rotation.md).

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
