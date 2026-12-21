---
title: "Restore from a backup"
description: "Restore from a backup"
---

Part of [Backup & Restore](./backup-restore.md).

## Restore Procedures

### Restoring the Database

Using `opentranscribe.sh`:

```bash
./opentranscribe.sh restore backups/opentranscribe_backup_20260310_020000.sql
```

:::warning[Destructive: full replace, not a merge]
This **replaces the database entirely**. A plain `pg_dump` file has no `DROP` statements, so replaying
it into a populated database fails on every statement while `psql` still reports success.
:::

The command:
1. **Confirms**: shows the current row counts and alembic head against the backup's, and requires
   typing the database name (`--yes` skips this for scripts).
2. **Takes a safety dump** of the current database (`--no-safety-dump` skips it; not recommended).
3. Stops the backend and all Celery workers.
4. **Drops and recreates** the database (`DROP DATABASE ... WITH (FORCE)`), so the target is empty.
5. **Replays** the dump in a single transaction: a failure rolls back to nothing, not a hybrid schema.
6. **Verifies** row and table counts and exactly one migration-version row matching the backup.
7. **Restarts services only if safe.** If the backup's alembic head matches what the database had
   before the restore, services restart. If not (an older, pre-upgrade backup under a newer
   application), they stay **stopped**, because restarting would run every migration between the two
   heads and carry the backup forward. Either roll the app back to match
   (`./opentranscribe.sh update --rollback`; it refuses across a release that added a service or moved a
   data service forward, such as 0.7.0 to 0.6.x, see
   [Rolling back to 0.6.x](./upgrading-to-0-7-0.md#rolling-back-to-06x)), or accept the forward
   migration with `--migrate-forward`.

Usage: `./opentranscribe.sh restore [--yes] [--no-safety-dump] [--from-s3] [--passphrase-file <path>] [--migrate-forward|--no-restart] <file>`.
`--passphrase-file` (a mode-600 file you own) decrypts a `.gpg` backup without a prompt.
`--migrate-forward` restarts unconditionally (a "recover data, stay on the current version" restore);
`--no-restart` never restarts, for orchestrated callers, and excludes `--migrate-forward`.

:::note[The object store and OpenSearch are not rolled back]
`backup` and `restore` cover **PostgreSQL and the speaker voiceprints** (the `.voiceprints.ndjson`
artifact), not media or the transcript search indexes. After a restore, media and search hits may be
ahead of or behind the database. Reindex from **Settings > Data & Storage > Search & Indexing** if the
file lists differ.
:::

### Restoring a custom-format (`-Fc`) or scheduled-backup dump

The same command handles **both** dump formats. It sniffs the `PGDMP` magic bytes and, for a
custom-format `.dump` or `.dump.gpg` (the in-app scheduled and S3 backup, or `pg_dump -Fc`), replays it
with `pg_restore --exit-on-error --single-transaction --no-owner --no-privileges` through the same
confirm, safety-dump, drop-recreate and verify sequence:

```bash
./opentranscribe.sh restore backups/opentranscribe-20260827-030000.dump
# or, encrypted:
./opentranscribe.sh restore backups/opentranscribe-20260827-030000.dump.gpg
```

The release rehearsal restores a scheduled backup (plain and with in-app encryption on) fetched this way,
after changing one row, and asserts the content digest equals the one taken before the backup.

:::danger[Restore with the script, not a hand-piped `pg_restore`]
Piping a dump into `pg_restore` or `psql` by hand does not guarantee an empty target: drifted data
survives, `alembic_version` can end with two conflicting rows, and `pg_restore` has already
committed the partial damage by the time it reports `errors ignored on restore`. Use
`./opentranscribe.sh restore` above; it guarantees an empty target before replaying.
:::

#### Restoring an S3-destination backup

An S3-destination scheduled backup exists **only in the bucket** — the local artifact is
deleted right after upload. The S3 credentials needed to fetch it back are encrypted in the
database, so:

**Fetch the artifact before anything destructive**: the credentials to reach your bucket live inside
the database a restore is about to drop.

```bash
./opentranscribe.sh restore --from-s3 opentranscribe-20260827-030000.dump
```

`--from-s3` fetches the named object out of the configured destination (via `app.scripts.fetch_backup`
in the backend container, the only place the decryption key is available) into
`${BACKUP_HOST_PATH:-./backups}`, verifies size and magic bytes, then runs the normal restore. It
refuses if the backend container is not running; the manual fallback is:

```bash
$DC exec -T backend python -m app.scripts.fetch_backup --list
$DC exec -T backend python -m app.scripts.fetch_backup opentranscribe-20260827-030000.dump
./opentranscribe.sh restore "${BACKUP_HOST_PATH:-./backups}/opentranscribe-20260827-030000.dump"
```

#### If you specifically need `pg_restore`'s parallel restore (`-j`)

The safe path uses `--single-transaction`, which is mutually exclusive with `-j`. For a very large
database you can run a parallel restore by hand, accepting that a failure leaves a hybrid schema:

```bash
# Stop services that use the database
$DC stop backend celery-worker celery-download-worker \
  celery-cpu-worker celery-redaction celery-cloud-asr-worker \
  celery-nlp-worker celery-embedding-worker celery-beat

# Guarantee an empty target first — pg_restore --clean is NOT enough (it only drops
# objects the dump itself knows about, so a later migration's table would survive).
$DC exec -T postgres psql -U postgres -d postgres \
  -c 'DROP DATABASE IF EXISTS "opentranscribe" WITH (FORCE);' \
  -c 'CREATE DATABASE "opentranscribe" OWNER "postgres";'

# Parallel restore — no atomicity guarantee: a failure partway through leaves a
# hybrid schema, not a clean rollback.
$DC exec -T postgres pg_restore -U postgres -d opentranscribe -j 4 \
  --no-owner --no-privileges < backup.dump

# Restart services. `up -d --no-deps`, not `start`: `start` refuses once the finished `migrate`
# container has been removed after a healthy start. A backup from an older release needs
# `$DC run --rm --no-deps migrate` before this line.
$DC up -d --no-deps backend celery-worker celery-download-worker \
  celery-cpu-worker celery-redaction celery-cloud-asr-worker \
  celery-nlp-worker celery-embedding-worker celery-beat
```

### Restoring object storage data

```bash
# Stop the object store (Silo)
$DC stop minio

# Restore volume from tar backup
docker run --rm -v opentranscribe_minio_data:/data -v $(pwd)/backups:/backup \
  alpine sh -c "rm -rf /data/* && tar xzf /backup/minio_data.tar.gz -C /data"

# Start the object store
$DC start minio
```

### Restoring OpenSearch

With a snapshot (see [Scheduled backups](./scheduled-backups.md#opensearch-snapshots-optional)), close
the indexes (`curl -X POST "http://localhost:5180/_all/_close"`) and restore it. Without one, reindex
from the database in the admin UI after PostgreSQL is restored.

### Restoring Configuration

```bash
# Restore .env (review before applying - may contain stale values)
cp backups/.env /opt/opentranscribe/.env

# Recreate all services to pick up configuration
./opentranscribe.sh restart
```

## Erased data after a restore

Restoring a backup taken before an erasure brings the erased data back. The daily erasure
reconciliation job (`gdpr.erasure_reconcile`) is what removes it again, and it does not depend on
which store was restored:

| What was restored | What reconciliation does |
|---|---|
| The **database** | Re-opens ledger entries from the on-disk journal (original request time and deadline kept) and re-erases any subject whose account or organization row is back, matching on id **and** uuid. |
| **OpenSearch only** (snapshot restore, `POST /search/repair-indices`, the speaker index rebuilt from its backup) | Asks every search index for documents belonging to completed erasures, one batched query per index per pass, and re-deletes what it finds. Each find is counted on the ledger entry (`resurrections_detected`) and audited. |
| An **organization member's** data (member erased, account kept) | Re-erases rows the member owns in that organization that were **created at or before** the erasure completed. Anything created later is the member's own new data and is never touched. A row handed to the member later (a colleague left and their organization content was transferred) counts from the hand-over, not from when it was made, so it is never mistaken for a restore. Rows with no creation time are reported (`org_member_needs_review`), not deleted. |

Things to know:

- An unreachable OpenSearch is reported as `index_unverified`, never as clean, and the check is retried.
- The check works through the ledger 500 entries per pass, least recently checked first, so a long
  ledger is covered over several daily passes. After upgrading, the first passes re-check every
  historical completed erasure.
- An id that a live account now holds is skipped and counted as `index_unverified` rather than
  deleted, because the documents might belong to that account.
- To run it now: `./opentr.sh shell celery-worker`, then dispatch `gdpr.erasure_reconcile`; the
  result lists `index_resurrections_redeleted`, `index_unverified`, `org_member_rerun`,
  `org_member_needs_review`, `self_erasure_due` and `self_erasure_executed`.
- Timestamps compared are database-side `now()` values; clock skew of seconds is irrelevant at this
  granularity.
