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

:::warning[Destructive — full replace, not a merge]
This **replaces the database entirely**. A plain `pg_dump` file has no `DROP`/`--clean`
statements, so replaying it into an already-populated database used to fail on every
statement while `psql` still reported success (issue #599) — and worse, could leave the
migration-tracking table with two conflicting rows. `restore` now guarantees an exact
restore instead.
:::

This command automatically:
1. **Confirms** — shows the current database's row counts and alembic head vs. the
   backup's, and requires typing the database name to proceed (skip with `--yes` for
   scripted use)
2. **Takes a safety dump** of the *current* database first (`--no-safety-dump` to skip —
   not recommended), so the pre-restore state is recoverable if anything goes wrong
3. Stops backend and all Celery workers
4. **Drops and recreates** the database (`DROP DATABASE ... WITH (FORCE)` + `CREATE
   DATABASE`), guaranteeing an empty target regardless of schema drift since the backup
5. **Replays** the dump inside a single transaction — a failure rolls back to nothing
   rather than leaving a half-restored, hybrid schema
6. **Verifies** the result (row/table counts, exactly one migration-version row matching
   the backup) before reporting success
7. **Restarts services only if it is safe to** — compares the backup's own alembic head
   against the head the database had immediately before the restore (i.e. what the
   currently-running application expects). If they match, services restart as before. If
   they **don't** — the common shape when restoring an older, pre-upgrade backup while a
   newer application is still running — services are left **stopped** instead, because
   restarting would immediately run every migration between the two heads and silently
   carry the backup forward, defeating the point of restoring it (issue #610). The command
   prints the two next moves: roll the app back to the version that matches the backup
   (`./opentranscribe.sh update --rollback`; it refuses across a release that added a service
   or moved a data service forward, such as 0.7.0 to 0.6.x, see
   [Rolling back to 0.6.x](./upgrading-to-0-7-0.md#rolling-back-to-06x)), or explicitly accept the forward migration
   with `--migrate-forward` if that's genuinely what you want (a "recover data, stay on
   the current version" restore, not a version rollback).

`opentranscribe.sh restore --help`-equivalent usage:
`./opentranscribe.sh restore [--yes] [--no-safety-dump] [--from-s3] [--migrate-forward|--no-restart] <file>`.

- `--migrate-forward` — accept that the currently-running (newer) application will
  migrate this restored backup forward on restart. Restarts unconditionally.
- `--no-restart` — never restart services after this restore, regardless of whether the
  heads match. Escape hatch for scripted/orchestrated callers that manage the restart
  themselves. Mutually exclusive with `--migrate-forward`.

:::note[MinIO / OpenSearch are not rolled back]
`opentranscribe.sh backup`/`restore` cover **PostgreSQL and the speaker voiceprints** (the
`.voiceprints.ndjson` artifact), not media or the transcript search indices. After a restore, MinIO (media
files) and the transcript indices in OpenSearch may be ahead of or behind the restored database —
media with no row, rows with no media, stale search hits. Reindex from **Settings → Data & Storage → Search & Indexing**
if the restored database's file list differs from what MinIO/OpenSearch currently have.
:::

### Restoring a custom-format (`-Fc`) or scheduled-backup dump

`./opentranscribe.sh restore` above handles **both** dump formats — it's the same command for
either, not a separate procedure. It sniffs the file's `PGDMP` magic bytes and, for a
custom-format `.dump`/`.dump.gpg` (what the in-app scheduled/S3 backup produces, and what
`pg_dump -Fc` produces manually), replays it with `pg_restore --exit-on-error
--single-transaction --no-owner --no-privileges` instead of `psql` — reusing the exact same
confirm / safety-dump / drop-recreate / verify sequence described above (issue #600):

```bash
./opentranscribe.sh restore backups/opentranscribe-20260827-030000.dump
# or, encrypted:
./opentranscribe.sh restore backups/opentranscribe-20260827-030000.dump.gpg
```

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

☠️ **Fetch the artifact BEFORE anything destructive happens** — the credentials to reach
your bucket live inside the very database a restore is about to drop.

```bash
./opentranscribe.sh restore --from-s3 opentranscribe-20260827-030000.dump
```

This fetches the named object out of the configured S3 destination (via
`app.scripts.fetch_backup` inside the backend container, the only place the decryption key
is available) into `${BACKUP_HOST_PATH:-./backups}`, verifying its size and magic bytes,
*then* runs the normal restore flow above. It refuses (naming the manual two-step below) if
the backend container isn't running. Manual fallback:

```bash
$DC exec -T backend python -m app.scripts.fetch_backup --list
$DC exec -T backend python -m app.scripts.fetch_backup opentranscribe-20260827-030000.dump
./opentranscribe.sh restore "${BACKUP_HOST_PATH:-./backups}/opentranscribe-20260827-030000.dump"
```

#### If you specifically need `pg_restore`'s parallel restore (`-j`)

`./opentranscribe.sh restore`'s safe path uses `--single-transaction`, which is **mutually
exclusive** with `-j`/`--jobs` (measured: `pg_restore: error: cannot specify both
--single-transaction and multiple jobs`) — so it deliberately forfeits parallel restore for
the atomicity guarantee (a failure rolls back to nothing, not a hybrid schema). An operator
who knowingly wants `-j` for a very large database can run it by hand, accepting that
tradeoff explicitly:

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

### Restoring MinIO Data

```bash
# Stop MinIO
$DC stop minio

# Restore volume from tar backup
docker run --rm -v opentranscribe_minio_data:/data -v $(pwd)/backups:/backup \
  alpine sh -c "rm -rf /data/* && tar xzf /backup/minio_data.tar.gz -C /data"

# Start MinIO
$DC start minio
```

### Restoring OpenSearch

If you have a snapshot:

```bash
# Close indices first
curl -X POST "http://localhost:5180/_all/_close"

# Restore from snapshot
curl -X POST "http://localhost:5180/_snapshot/backup_repo/snapshot_20260310/_restore?wait_for_completion=true"
```

If you do not have a snapshot, reindex from the database using the Admin UI after PostgreSQL is restored.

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
