---
title: Backup & Restore
description: Backup strategies, restore procedures, and disaster recovery
---

This guide covers backup strategies, restore procedures, and disaster recovery for OpenTranscribe deployments.

What to Back Up: see [Data stores and volumes](../configuration/data-stores.md).

## Database Backup

### Using opentranscribe.sh (Recommended)

The built-in backup command creates a timestamped SQL dump:

```bash
./opentranscribe.sh backup
```

This creates **two** files:

| File | Contents |
|---|---|
| `./backups/opentranscribe_backup_YYYYMMDD_HHMMSS.sql` | the PostgreSQL dump |
| `./backups/opentranscribe_backup_YYYYMMDD_HHMMSS.sql.voiceprints.ndjson` | every speaker/voiceprint document from OpenSearch, its index mapping, and a content digest |

Both files are created readable by their owner only (mode `600`), because a dump holds user
data and encrypted credentials.

The second file is not optional and not a convenience: PostgreSQL holds no embedding
vectors, so the dump on its own contains none of the deployment's biometric data. If the
export fails (OpenSearch down, for example) the whole `backup` command fails rather than
reporting success on a half-backup. `restore` locates the artifact from the dump's name, so
**move and store the pair together**.

With `--encrypt`, the artifact is encrypted too (`…​.voiceprints.ndjson.gpg`) and gpg
prompts twice — once per file. Use the same passphrase for both.

:::note[`opentranscribe.sh`, not `opentr.sh`]
`opentranscribe.sh` is the management script the installer places next to your
compose files — it is what you have. `opentr.sh` is the *development* script and
only exists in a git clone of the repository; it shares the exact same `backup`/
`restore` flags and behavior (`./opentranscribe.sh backup [--encrypt]`,
`./opentranscribe.sh restore [--yes] [--no-safety-dump] [--from-s3]
[--migrate-forward|--no-restart] <file>`), so every recipe on this page reads
identically for either script — only the leading command name differs.
:::

Docker Compose commands on this page are written with `$DC`, short for
`docker compose $(./opentranscribe.sh compose-files 2>/dev/null)`: Docker Compose run against the
exact files your stack was started with (a bare `docker compose` can miss overlays). Define it once
per shell:

```bash
DC="docker compose $(./opentranscribe.sh compose-files 2>/dev/null)"
```

### Backing up or restoring a `--fresh` stack (developers)

In a git clone, `./opentr.sh backup` and `./opentr.sh restore` accept `--fresh <name>` and then address only that
isolated `otfresh-<name>` project, never the default one:

```bash
./opentr.sh backup --fresh test1
./opentr.sh restore --fresh test1 backups/<file>.sql
```

An unknown deployment name or an unknown flag is refused. To delete a fresh deployment use `./opentr.sh fresh-destroy <name>`; `remove` and `purge` act on the default stack only and refuse `--fresh`. Without `--fresh` they act on the default stack.

### Encrypted Backup

:::warning
Plain backups contain **every user's transcripts in plaintext SQL**. Encrypt any backup that
leaves the host (offsite copies, cloud storage, USB drives).
:::

```bash
./opentranscribe.sh backup --encrypt
```

This pipes `pg_dump` directly into GPG symmetric encryption (AES-256) — the plaintext dump
never touches disk — and prompts for a passphrase. The result is
`./backups/opentranscribe_backup_YYYYMMDD_HHMMSS.sql.gpg`.

Restore detects `.gpg` files automatically:

```bash
./opentranscribe.sh restore backups/opentranscribe_backup_YYYYMMDD_HHMMSS.sql.gpg
```

Store the passphrase in a password manager — an encrypted backup without its passphrase is
unrecoverable. (`--encrypt` requires `gpg`; install with `apt install gnupg` /
`brew install gnupg`.)

### Manual pg_dump

For more control over the backup process:

```bash
# Full database dump
$DC exec -T postgres pg_dump -U postgres opentranscribe > backup.sql

# Compressed backup (recommended for large databases)
$DC exec -T postgres pg_dump -U postgres opentranscribe | gzip > backup.sql.gz

# Custom format (supports parallel restore for a manual pg_restore — but see the
# --single-transaction/-j note under Restore Procedures: ./opentranscribe.sh restore's safe path
# deliberately does NOT use -j, so it does not get that parallelism)
$DC exec -T postgres pg_dump -U postgres -Fc opentranscribe > backup.dump
```

Automated Backups (in-app, recommended), Scheduling outside the app: see [Scheduled backups, media mirror and alerts](./scheduled-backups.md).

## MinIO / Storage Backup

:::tip[Prefer the in-app Media Mirror]
The scheduled, incremental, never-deleting
[Media Mirror](./scheduled-backups.md#media-mirror-in-app-incremental) covers this automatically —
the manual `mc` approaches below remain useful for one-off copies and
non-standard destinations.
:::

The bundled object store (the `minio` service, which runs Silo from 0.6.0) holds all uploaded
media files. Back up using its bundled client (`mc`, an alias for `mcli`):

```bash
# Use mc from within the object store container (no install needed)
$DC exec minio mc alias set local http://localhost:9000 $MINIO_ROOT_USER $MINIO_ROOT_PASSWORD

# Mirror all buckets to a local directory
$DC exec minio mc mirror local/ /backup-destination/

# Or run the client from the same image, on the compose network
#   docker run --rm -it --network <project>_default --entrypoint /bin/sh <image ref from the minio service>
# Or from the host with a separately installed mc
mc alias set opentranscribe http://localhost:5178 $MINIO_ROOT_USER $MINIO_ROOT_PASSWORD
mc mirror opentranscribe/ ./backups/minio/
```

### Volume-Level Backup

Alternatively, back up the Docker volume directly:

```bash
# Stop MinIO to ensure consistency
$DC stop minio

# Copy volume data
docker run --rm -v opentranscribe_minio_data:/data -v $(pwd)/backups:/backup \
  alpine tar czf /backup/minio_data_$(date +%Y%m%d).tar.gz -C /data .

# Restart MinIO
$DC start minio
```

:::warning
Volume-level backups require stopping the MinIO container to ensure data consistency. Use `mc mirror` for online backups.
:::

## OpenSearch Backup

OpenSearch indices can be rebuilt by reindexing from PostgreSQL, but backing them up avoids reindex time.

### Snapshot Repository

```bash
# Register a snapshot repository (filesystem-based)
curl -X PUT "http://localhost:5180/_snapshot/backup_repo" -H 'Content-Type: application/json' -d '{
  "type": "fs",
  "settings": {
    "location": "/usr/share/opensearch/backup"
  }
}'

# Create a snapshot
curl -X PUT "http://localhost:5180/_snapshot/backup_repo/snapshot_$(date +%Y%m%d)?wait_for_completion=true"

# List snapshots
curl -s "http://localhost:5180/_snapshot/backup_repo/_all" | python3 -m json.tool
```

:::note
For filesystem snapshots, you need to mount a backup directory into the OpenSearch container and add `path.repo` to the OpenSearch configuration. For most deployments, simply reindexing after a restore is simpler.
:::

### Rebuilding Instead of Restoring

If you skip OpenSearch backups, you can rebuild indices after restoring PostgreSQL:

1. Start all services
2. Open **Settings → Data & Storage → Search & Indexing** in the UI
3. Click **Re-index All Transcripts** to rebuild search indices from the database

## Configuration Backup

Always back up your environment configuration:

```bash
# Back up .env (contains secrets - store securely)
cp .env ./backups/.env.$(date +%Y%m%d)

# Back up any custom compose overrides
cp deploy/compose/docker-compose.local.yml ./backups/ 2>/dev/null
cp deploy/compose/docker-compose.gpu-scale.yml ./backups/ 2>/dev/null
```

:::danger
The `.env` file contains database passwords, API keys, and encryption keys. Store configuration backups securely and never commit them to version control.
:::

## Model Cache

The model cache (`${MODEL_CACHE_DIR:-./models}/`) contains downloaded AI model weights (several GB). The engine does not download them on first use: after a restore without them, run `./opentranscribe.sh download-models` (or `scripts/ops/download-models.sh`) before the engine is ready. Backing them up is only necessary for **offline/air-gapped deployments**.

```bash
# Only needed for offline deployments
tar czf backups/models_$(date +%Y%m%d).tar.gz -C ${MODEL_CACHE_DIR:-./models} .
```

Restore Procedures, Erased data after a restore: see [Restore from a backup](./restore.md).

## Disaster Recovery

Rebuilding from nothing on a new server uses the same restore procedures as above, in this order:

1. Install Docker and Docker Compose, then install OpenTranscribe (the installer, or a clone of the
   repository) in `/opt/opentranscribe`.
2. Restore the configuration ([Restoring Configuration](./restore.md#restoring-configuration)): `.env` first,
   including `ENCRYPTION_KEY` and `MINIO_KMS_SECRET_KEY`, without which stored secrets and encrypted
   media are unreadable.
3. Start the data services only: `$DC up -d postgres minio redis opensearch`, and wait for
   `$DC exec postgres pg_isready -U postgres`.
4. Restore the database and its voiceprints artifact
   ([Restoring the Database](./restore.md#restoring-the-database)): `./opentranscribe.sh restore <dump>`. It
   drops and recreates the database, replays the dump atomically and verifies the result; do not
   pipe the dump into `psql` by hand.
5. Restore the object store ([Restoring MinIO Data](./restore.md#restoring-minio-data)), or, if media was lost,
   see [Storage recovery](./storage-recovery.md).
6. Start everything with `./opentranscribe.sh start`. The one-shot `migrate` service applies any
   pending migrations before the backend starts.
7. Rebuild the search index from the database (**Settings > Data & Storage > Search & Indexing**, or
   `POST /api/search/reindex`) unless you restored an OpenSearch snapshot, then check
   `curl -f http://localhost:5174/health/ready`.

### RTO/RPO Considerations

| Metric | Target | How to Achieve |
|--------|--------|----------------|
| **RPO** (max data loss) | 24 hours | Daily database backups |
| **RPO** (aggressive) | 1 hour | Hourly database backups + WAL archiving |
| **RTO** (time to recover) | 1-2 hours | Documented recovery runbook + tested backups |
| **RTO** (aggressive) | 15-30 minutes | Pre-staged infrastructure + automated restore scripts |

For lower RPO, consider PostgreSQL WAL (Write-Ahead Log) archiving for point-in-time recovery.

## Testing Backups

Untested backups are not backups. The real check is to restore onto a throwaway deployment:
`./opentranscribe.sh restore` handles both dump formats, recreates the database, replays it
atomically and verifies the result. To check a plain SQL dump without touching the live database,
replay it into an empty scratch database and compare row counts:

```bash
$DC exec postgres createdb -U postgres opentranscribe_test

# ON_ERROR_STOP so a replay failure is loud, not silent. No DROP needed: the database is empty.
$DC exec -T postgres psql -v ON_ERROR_STOP=1 -U postgres opentranscribe_test < backups/opentranscribe_backup_latest.sql

$DC exec postgres psql -U postgres opentranscribe_test -c "
  SELECT 'users' as table_name, count(*) FROM \"user\"
  UNION ALL
  SELECT 'media_files', count(*) FROM media_file
  UNION ALL
  SELECT 'transcripts', count(*) FROM transcript_segment;
"

$DC exec postgres dropdb -U postgres opentranscribe_test
```

For a custom-format (`-Fc`) or scheduled-backup dump use `pg_restore` in place of the replay, with
`--exit-on-error --single-transaction --no-owner --no-privileges`, so a failure rolls back to
nothing instead of leaving a hybrid schema.

:::tip
Schedule a quarterly disaster recovery drill where you restore from backup onto a separate machine to validate the entire recovery process end-to-end.
:::
