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
[Performance Tuning](./opensearch-tuning.md#opensearch-heap-what-it-is-actually-for).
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
