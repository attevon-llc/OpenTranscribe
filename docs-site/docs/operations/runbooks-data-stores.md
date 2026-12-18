---
title: "Runbooks: database, search, disk and memory"
description: "Runbooks: database, search, disk and memory"
---

Part of [Operational Runbooks](./runbooks.md).

## Runbook: Database Connection Issues

**Symptoms**: Backend returns 500 errors. Logs show `connection refused`, `too many connections`, or `connection pool exhausted`. API requests hang or timeout.

:::note[Database user]
The commands in this runbook use the default `POSTGRES_USER=postgres` and database `opentranscribe`. Substitute your own `POSTGRES_USER` if you changed it.
:::

**Diagnosis**:

1. `$DC ps postgres` and `$DC exec postgres pg_isready -U postgres`.
2. Connection count against the budget (`PG_MAX_CONNECTIONS` minus 3 reserved slots, 197 by default): `$DC exec postgres psql -U postgres -c "SELECT count(*) FROM pg_stat_activity;"`.
3. `./opentranscribe.sh logs backend | grep -i "connection\|pool\|database"`.

**Resolution**:

- *PostgreSQL is down:* `$DC restart postgres`, wait for `pg_isready`, then `$DC restart backend` to reconnect.
- *Pool exhausted (requests answer `503 server_busy` after `DB_POOL_TIMEOUT_SECONDS`):* do not raise `DB_POOL_SIZE` or `DB_MAX_OVERFLOW` first. The pools are sized so that `UVICORN_WORKERS x (DB_POOL_SIZE + DB_MAX_OVERFLOW + 1)` plus the workers' connections stay under `PG_MAX_CONNECTIONS - 3`; a bigger pool pushes the total over and the last process fails with `too many clients already`. If the count is close to the limit, raise `PG_MAX_CONNECTIONS` in `.env` (about 30 more per extra API worker) and run `./opentranscribe.sh restart`. If it is far below, slow work is holding connections or one leaks ([Scaling and sizing](./scaling-and-sizing.md#3-size-the-database-connection-budget)).
- *Connections leak (count keeps growing):* end idle ones, then `$DC restart backend`:

  ```bash
  $DC exec postgres psql -U postgres -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE state = 'idle' AND query_start < now() - interval '10 minutes';"
  ```

**Prevention**: monitor the connection count against the budget ([Monitoring](./monitoring.md)) and keep `PG_MAX_CONNECTIONS` ahead of any worker or concurrency increase ([Scaling and sizing](./scaling-and-sizing.md)).

---

## Runbook: OpenSearch Index Corruption

**Symptoms**: Search returns no results or incomplete results. Admin panel shows index health as "red" or "yellow". Logs show `index_not_found_exception` or shard allocation errors.

**Diagnosis** (ports are the published `OPENSEARCH_PORT`, 5180): `curl -s http://localhost:5180/_cluster/health`, `/_cat/indices?v`, `/_cat/shards?v | grep UNASSIGNED`, `/_cat/aliases?v` (the speaker alias).

**Resolution**:

*Missing or corrupt transcription index:* rebuild it from the database (the source of truth): **Settings** > **Data & Storage** > **Search & Indexing**, check **Index Health**, **Repair Indices** for a red index, then **Re-index All Transcripts** (or `POST /api/search/reindex` with an admin token).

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

**Prevention**: run OpenSearch on reliable storage (not network-mounted volumes), watch cluster health, and keep database backups: the database is the source of truth, not OpenSearch.

---

## Runbook: Full Disk Space

**Symptoms**: Uploads fail. Container logs show `No space left on device`. Docker commands fail. Services crash and cannot restart.

**Diagnosis**: `df -h /`, `docker system df`, and `du -sh /var/lib/docker/* ./models/* ./backups/*`.

**Resolution**:

1. **Clean Docker**: `docker system prune -f` and `docker image prune -a -f --filter "until=168h"`. Do NOT run `docker volume prune`: it deletes every volume no running container uses, including the data volumes of a stopped OpenTranscribe stack (and of other projects on a shared host).
2. **Temp files**: `$DC exec backend rm -rf /tmp/yt-dlp-*`.
3. **Old backups**: `ls -lhS backups/`, then `find backups/ -name "opentranscribe_backup_*" -mtime +30 -delete`. A dump and its `.voiceprints.ndjson` share the prefix; delete them together, never one without the other.
4. **Model cache**: set `MODEL_CACHE_DIR` in `.env` to a path on a larger disk, run `./scripts/ops/fix-model-permissions.sh`, then `./opentranscribe.sh restart`.

**Prevention**: alert on disk usage at 80% and 90%, rotate backups automatically, keep Docker storage and the model cache on a separate volume, and run `docker system prune` periodically.

---

## Runbook: Failed Database Migration

**Symptoms**: The stack does not come up after an update, the `migrate` container exits with a
non-zero code, or the backend never starts. Logs show `alembic.util.exc.CommandError`,
`Can't locate revision`, or `Target database is not up to date`. In the shipped production, lite and
offline files the backend does not migrate itself: the one-shot `migrate` service
(`python -m app.startup.migrate`) does, and `backend` and the workers wait for it to exit
successfully. See [How migrations run](./upgrading.md#how-migrations-run).

**Diagnosis**:

1. `./opentranscribe.sh logs migrate` and `$DC ps -a migrate`. The exit code says what happened: `1` a migration failed, `3` another session held the migration lock past `MIGRATION_LOCK_TIMEOUT_S`, `4` the database did not accept connections.
2. In `./opentranscribe.sh shell backend`: `alembic current` and `alembic history --verbose`.

**Resolution**:

- *No Alembic stamp (fresh or legacy database):* the runner stamps it itself. If that fails, in the backend shell run `alembic stamp <current_version>` then `alembic upgrade head`.
- *A migration partly applied:* inspect the table (`./opentranscribe.sh shell postgres`, then `psql -U postgres -d opentranscribe -c "\d+ <table_name>"`), complete the migration by hand, or stamp past it with `alembic stamp <target_revision>` when the schema is already correct.
- *Roll back:* `alembic downgrade -1`, or `alembic downgrade <revision_id>`.

After fixing the cause, run `./opentranscribe.sh start` again: it re-runs `migrate` before the backend. Development checkouts only, and it destroys all data: `./opentr.sh reset dev`.

**Prevention**: write idempotent SQL in migrations (`IF NOT EXISTS`, `IF EXISTS`), test them on a throwaway stack (`./opentr.sh start dev --fresh <name>`), and run `./opentranscribe.sh backup` before applying migrations in production.

---

## Runbook: High Memory Usage

**Symptoms**: System becomes sluggish. Docker containers are killed by the OOM killer. `docker stats` shows high memory consumption. Swap usage is high.

**Diagnosis**: `docker stats --no-stream --format "table {{.Name}}\t{{.MemUsage}}\t{{.MemPerc}}"` shows the largest consumer, and `free -h` the host.

**Resolution**:

- *OpenSearch:* lower the JVM heap in `.env`, `OPENSEARCH_JAVA_OPTS=-Xms1g -Xmx1g` (default 4g), then restart it. 1 GB is the measured floor for the default embedding model; below it a model reports `DEPLOY: COMPLETED` and then fails to embed ([OpenSearch heap](./opensearch-tuning.md#opensearch-heap-what-it-is-actually-for)).
- *Engine:* expected sizes are in [Footprints](./footprints.md); `$DC restart ot-engine` releases what it holds.
- *A Celery worker:* `$DC restart celery-worker`.
- *PostgreSQL:* `PG_SHARED_BUFFERS` (default 256MB) only on very small hosts, then restart postgres.
- *Container limits:* add `deploy.resources.limits.memory` per service in `docker-compose.yml` (for example `2G` for `backend` and `opensearch`).

**Prevention**: set memory limits on all containers, watch memory trends, and size the server from the hardware table in [Production Deployment](./production-deployment.md#hardware-verification).
