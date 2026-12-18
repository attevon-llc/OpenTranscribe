---
title: Operational Runbooks
description: Step-by-step procedures for common production scenarios
---

Step-by-step procedures for common production problems.

:::info[Which script and which compose command?]
Commands lead with the script of an **installed** deployment, `./opentranscribe.sh` (`start`, `stop`, `restart`, `status`, `logs [service]`, `shell [service]`, `backup`, `restore`, `health`). From a **git checkout** use `./opentr.sh` (`./opentr.sh logs backend`, `./opentr.sh restart-backend`). Never run a bare `docker compose` in either: it misses the overlay files your stack was started with and can attach to a different database or storage volume.

For a Compose command with no script wrapper (`exec`, `ps`), use the files your stack uses: `DC="docker compose $(./opentranscribe.sh compose-files 2>/dev/null)"`. In a checkout, `./opentr.sh restart-backend --only <service>` replaces `$DC restart <service>`, and `./opentr.sh shell <service>` replaces `$DC exec <service> ...`.

`restart` of one service does **not** re-read `.env` (Compose fixes a container's environment at creation). After changing `.env`, use `./opentranscribe.sh restart`, or `./opentr.sh stop` then `./opentr.sh start dev|prod`.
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

1. `./opentranscribe.sh status` and `$DC ps -a` show which services fail.
2. Read the logs of the failing service; a service that waits for `migrate` never starts when the migration fails, so read `migrate` first: `./opentranscribe.sh logs migrate`, then `backend`, `frontend`, `postgres`.
3. Port conflicts: `ss -tlnp | grep -E '5173|5174|5175|5179|5180'`.
4. `.env` exists and is valid (no spaces around `=`, no missing quotes); `diff .env .env.example` shows missing variables.
5. `docker info` shows whether the daemon runs; `docker stats --no-stream` shows resource limits when containers keep restarting.

**Resolution**:

- *Port in use:* find it with `lsof -i:5174`. If it is another OpenTranscribe stack (including a `--fresh` deployment), stop it properly (`./opentranscribe.sh stop`; in a checkout `./opentr.sh stop`, or `./opentr.sh stop --fresh <name>`), or change the port in `.env` (`BACKEND_PORT=5184`). Never `kill` a container process: a SIGKILL mid-task can wedge a CUDA context and require a machine restart.
- *Backend fails on startup:* `./opentranscribe.sh logs backend | tail -50` names the missing variable or refused setting.
- *Docker daemon:* `sudo systemctl restart docker`, then `./opentranscribe.sh restart`.

**Prevention**: keep `.env` in sync with `.env.example` when upgrading, test configuration changes in development, and run `./opentranscribe.sh status` after starting.

---

## Runbook: Rolling back past self-service erasure

**When**: you are rolling back to a release before self-service account erasure, or downgrading the migration that added it (`v455`). Older code ignores the new ledger columns and treats a waiting self-service request as an ordinary deferred erasure, so it would erase the account **early**.

1. Switch off **Self-service account erasure** in **Settings > Privacy & Redaction** (super administrator), or `PUT /api/admin/self-erasure` with `{"enabled": false}`. New requests are refused (404).
2. List the open requests (ledger entries with `status = deferred` and `deferred_reason = grace_period`) and let them run, or ask the people to cancel in **Settings > Profile & Security**.
3. Downgrade only when none are open: it **refuses** while any is open, and deletes cancelled requests (their status does not exist in the old schema). Then roll the code back.

Worst-case execution lag after a waiting period ends is one reconciliation pass (daily by default).

---

Runbook: Credential Rotation: see [Rotate credentials and secrets](./credential-rotation.md).

## Runbook: Model Re-Download

**Symptoms**: AI models are corrupted, producing garbled output, or you need to switch to a different model version. Or you want to force a fresh download after a failed partial download.

**Diagnosis**: `ls -la ${MODEL_CACHE_DIR:-./models}/engine/` and `./opentr.sh engine models status` (source checkout: `verified`, `stale`, `unverified` or `failed` per set); look for lock or partial files with `find ${MODEL_CACHE_DIR:-./models} -name "*.lock" -o -name "*.incomplete"`.

**Resolution**:

```bash
# Re-pull one engine model set (refuses a file that differs from its pinned sha256)
./opentr.sh engine models pull --set diar && ./opentr.sh engine models verify --set diar

# Re-download everything: stop, clear the cache, fix permissions, provision again, start
./opentranscribe.sh stop
rm -rf ${MODEL_CACHE_DIR:-./models}/*
./scripts/ops/fix-model-permissions.sh
./opentranscribe.sh download-models      # the engine is not ready without its models
./opentranscribe.sh start
```

`./opentranscribe.sh download-models` also pre-downloads models for an offline deployment; transfer them to an air-gapped host with `rsync`. Clearing only `${MODEL_CACHE_DIR:-./models}/engine/` makes the engine not ready and jobs fail until it is provisioned again.

---

## Runbook: WebSocket Connection Issues

**Symptoms**: The UI does not update in real-time after uploading files. Progress bars do not animate. Transcription completes but the UI still shows "Processing". Browser console shows WebSocket errors.

**Diagnosis**:

1. The browser console (F12) shows `WebSocket connection to 'ws://...' failed`, `ERR_CONNECTION_REFUSED` or `403 Forbidden`.
2. Test the endpoint: `wscat -c ws://localhost:5174/api/ws`.
3. `./opentranscribe.sh logs backend | grep -i "websocket\|upgrade"`, and with NGINX `./opentranscribe.sh logs nginx`.

**Resolution**:

- *Development (no NGINX):* `curl http://localhost:5174/health/ready`, restart the backend (`$DC restart backend`), hard-refresh the browser.
- *Production:* NGINX must proxy `/api/ws` with the upgrade headers and a long read timeout (the shipped `nginx/site.conf.template` does):

  ```nginx
  location /api/ws {
      proxy_pass http://backend:8080;
      proxy_http_version 1.1;
      proxy_set_header Upgrade $http_upgrade;
      proxy_set_header Connection "upgrade";
      proxy_read_timeout 86400;
  }
  ```

- *Connects but no updates:* check that the worker sends notifications (`./opentranscribe.sh logs celery-worker | grep -i "notification\|websocket"`) and Redis answers (`$DC exec redis sh -c 'redis-cli ${REDIS_PASSWORD:+-a "$REDIS_PASSWORD"} ping'`), since Redis pub/sub carries the messages.

**Prevention**:
- In production, always use the provided NGINX configuration which includes WebSocket support
- Test WebSocket functionality after any NGINX configuration changes
