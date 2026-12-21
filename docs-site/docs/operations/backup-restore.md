---
title: Backup & Restore
description: Backup strategies, restore procedures, and disaster recovery
---

Backups, restores and the first steps of disaster recovery for OpenTranscribe. What to back up:
[Data stores and volumes](../configuration/data-stores.md). Restoring: [Restore from a backup](./restore.md).
Scheduled backups, the Media Mirror and alerts: [Scheduled backups](./scheduled-backups.md).
Whether your backups are sound: [Backup audit](./backup-audit.md).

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

Both are created readable by their owner only (mode `600`). The second file is not optional:
PostgreSQL holds no embedding vectors, so the dump alone has none of the deployment's biometric data.
If the export fails (OpenSearch down), the whole `backup` command fails rather than reporting a
half-backup. `restore` locates the artifact from the dump's name, so **store the pair together**.

With `--encrypt`, the artifact is encrypted too (`…​.voiceprints.ndjson.gpg`) and gpg
prompts twice — once per file. Use the same passphrase for both.

`opentr.sh` (git clone only) has the same `backup` and `restore` flags (`restore [--yes]
[--no-safety-dump] [--from-s3] [--migrate-forward|--no-restart] <file>`); only the command name
differs. Compose commands here use `$DC`, short for
`DC="docker compose $(./opentranscribe.sh compose-files 2>/dev/null)"`, so they run against the exact
files your stack was started with.

### Backing up or restoring a `--fresh` stack (developers)

In a git clone, `./opentr.sh backup --fresh <name>` and `./opentr.sh restore --fresh <name> <file>`
address only that isolated `otfresh-<name>` project. See [Fresh deployments](./fresh-deployments.md).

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

#### Unattended encrypted backups

For cron or other scripts, read the passphrase from a file instead of the prompt:

```bash
install -m 600 /dev/null /etc/opentranscribe/backup.pass     # then put the passphrase in it
./opentranscribe.sh backup --encrypt --passphrase-file /etc/opentranscribe/backup.pass
./opentranscribe.sh restore --yes --passphrase-file /etc/opentranscribe/backup.pass backups/<file>.sql.gpg
```

The file must be mode `600` and owned by the user running the command, or the command refuses. gpg runs
in batch mode (`--batch --pinentry-mode loopback --passphrase-file`), so the passphrase never appears in
the process list, the log or the environment. Without the option the interactive prompt stays the default.
The release rehearsal proves this end to end: an encrypted backup leaves no plain dump, a wrong
passphrase file restores nothing, and the right one restores the same content digest.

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

## Object storage backup

The scheduled, incremental [Media Mirror](./scheduled-backups.md#media-mirror-in-app-incremental)
covers the object store; the manual copies below suit one-off or non-standard destinations. The
bundled object store (the `minio` service, which runs Silo) holds all uploaded media. Mirror it
online with its bundled client (`mc`, an alias for `mcli`):

```bash
$DC exec minio mc alias set local http://localhost:9000 $MINIO_ROOT_USER $MINIO_ROOT_PASSWORD
$DC exec minio mc mirror local/ /backup-destination/
```

Or back up the volume, which needs the container stopped for consistency:

```bash
$DC stop minio
docker run --rm -v opentranscribe_minio_data:/data -v $(pwd)/backups:/backup \
  alpine tar czf /backup/minio_data_$(date +%Y%m%d).tar.gz -C /data .
$DC start minio
```

## OpenSearch, configuration and models

- **OpenSearch** can be rebuilt from PostgreSQL (**Settings > Data & Storage > Search & Indexing >
  Re-index All Transcripts**), but the speaker and voiceprint indexes are not: the `backup` artifact
  carries them. Snapshots to avoid a reindex are in
  [Scheduled backups](./scheduled-backups.md#opensearch-snapshots-optional).
- **Configuration:** `cp .env ./backups/.env.$(date +%Y%m%d)`, plus any custom overlays. It holds
  database passwords, API keys and encryption keys: store it securely, never in version control.
- **Model cache** (`${MODEL_CACHE_DIR:-./models}/`): only worth backing up for offline deployments.
  After a restore without it, run `./opentranscribe.sh download-models` (`scripts/ops/download-models.sh`
  in a clone) before the engine is ready.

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
5. Restore the object store ([Restoring object storage data](./restore.md#restoring-object-storage-data)), or, if media was lost,
   see [Storage recovery](./storage-recovery.md).
6. Start everything with `./opentranscribe.sh start`. The one-shot `migrate` service applies any
   pending migrations before the backend starts.
7. Rebuild the search index from the database (**Settings > Data & Storage > Search & Indexing**, or
   `POST /api/search/reindex`) unless you restored an OpenSearch snapshot, then check
   `curl -f http://localhost:5174/health/ready`.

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
