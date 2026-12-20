---
title: "Scheduled backups, media mirror and alerts"
description: "Scheduled backups, media mirror and alerts"
---

Part of [Backup & Restore](./backup-restore.md).

### Automated Backups (in-app, recommended)

A **built-in scheduler** runs on the stack's `celery-beat` service: no host cron or systemd timer.
It is configured in the admin UI under **Settings > Data & Storage > Database Backups** and stored in
the database, so changes need no restart.

Start the stack with the backup overlay so a destination is mounted:

```bash
./opentr.sh start dev --with-backup     # mounts BACKUP_HOST_PATH (default ./backups) at /backups
```

On a production install (`./opentranscribe.sh` has no `--with-*` flags) set
`BACKUP_OVERLAY_ENABLED=true` in `.env`; it selects the same
`deploy/compose/docker-compose.backup.yml` overlay. It is off by default because the overlay also
sets `path.repo` on OpenSearch, which recreates that container on the next `start` or `update`.

In the admin UI:

- **Enable** it and set a **cron schedule** (default `0 3 * * *`, 03:00 daily UTC).
- Choose a **destination**: the mounted **local folder** (`BACKUP_HOST_PATH`), or an
  **S3-compatible bucket** (endpoint, region, bucket, prefix, keys). The secret is encrypted at rest
  (AES-256-GCM), never returned by the API, and a **Test Connection** button validates it. Point it at
  a bucket on another machine or provider so a host failure cannot take your backups with it.
- Set **GFS retention** (daily / weekly / monthly counts; default 7 / 4 / 12).
- Optionally enable **gpg encryption** (a passphrase file path; `gnupg` ships in the production image).
- **Run Now** takes an immediate backup and shows the last result.

A `backup.check_schedule` beat task evaluates the cron every few minutes and dispatches `backup.run`,
which runs `pg_dump --format=custom` from the worker, optionally encrypts, uploads and prunes by the GFS
policy. An unreachable destination records a clear status and never crashes the task.

Restore an in-app backup with `./opentranscribe.sh restore` like any other (for an encrypted one add
`--passphrase-file <the passphrase file>`; the release rehearsal restores both the plain and the encrypted
scheduled dump to the same content digest): see
[Restoring a custom-format (-Fc) or scheduled-backup dump](./restore.md#restoring-a-custom-format--fc-or-scheduled-backup-dump)
and, for an S3 destination (`--from-s3`),
[Restoring an S3-destination backup](./restore.md#restoring-an-s3-destination-backup).

#### OpenSearch snapshots (optional)

Each scheduled dump is followed by an OpenSearch snapshot, **on by default** (**Include OpenSearch
snapshot** in the same panel). The transcript and chunk indexes are rebuildable from PostgreSQL, so for
them the snapshot only saves reindex time. The speaker index (`speakers_v5`; `speakers_v3` or
`speakers_v4` on an install that has not finished the voiceprint upgrade) is **not** rebuildable, so
the snapshot is its only scheduled copy; the run records how many voiceprints it covered or left out.

- It runs only after a successful dump and never fails the backup. The panel shows a separate status
  (`ok`, `skipped`, `unsupported`, `error`).
- It uses a filesystem repository named `opentranscribe_backup`, which needs the `path.repo`
  allow-list. The backup overlay sets it and bind-mounts `BACKUP_HOST_PATH/opensearch-snapshots`. Without
  the overlay the dump still succeeds and the status is `unsupported`.
- Names share the dump's `opentranscribe-YYYYMMDD-HHMMSS` stem and the same GFS retention. The image
  has no `repository-s3` plugin, so snapshots stay on the local `fs` path even with an S3 destination.

To restore one (only to skip a reindex), close the affected indexes, then:

```bash
curl -s "http://localhost:5180/_snapshot/opentranscribe_backup/_all" | python3 -m json.tool
curl -X POST "http://localhost:5180/_snapshot/opentranscribe_backup/opentranscribe-20260607-030000/_restore?wait_for_completion=true"
```

#### Media Mirror (in-app, incremental)

The database dump protects metadata; the **Media Mirror** protects the **irreplaceable originals** in
the object store. It incrementally copies the media bucket to a second location on its own schedule.
**Default off**; enable it under **Settings > Data & Storage > Database Backups > Media Mirror**.

- **Included:** uploaded and URL-imported originals, thumbnails and speaker avatars. **Excluded:**
  regenerable data (`temp/`, `derived/`, `bulk/`, and the `processed-videos` cache bucket).
- **Incremental:** objects are compared by size plus ETag (single-part checksums only), so the nightly
  delta is small. The first run copies everything and can take hours. A Redis lock prevents overlapping
  runs, and failed objects are retried on the next pass.
- **It never deletes.** Files removed from the source (a bad bulk delete, ransomware) stay in the
  mirror until you remove them; the destination interface has no delete operation. The mirror grows
  monotonically, so prune it manually if you need the space.
- **Destination**, separate from the dumps: a **local folder** (start with the backup overlay;
  `BACKUP_MIRROR_HOST_PATH`, default `./media-mirror`, is mounted at `/media-mirror`; use a NAS or second
  disk) or an **S3-compatible bucket** with the same encrypted, write-only secret and Test Connection.
- **Schedule:** a cron (default `30 3 * * *`) and a per-object throttle in ms. It runs on the
  **download** worker, never the GPU worker.
- **Observability:** a failed run notifies every admin (`media_mirror_status`); Prometheus exposes
  `media_mirror_last_success_timestamp_seconds`, `media_mirror_last_status`,
  `media_mirror_runs_total{result}` and `media_mirror_last_run_objects{outcome}`.

**Restoring from the mirror.** The mirror keeps the bucket's key layout, so restoring is a straight
copy back. Restore the database dump from the same point in time first, then the media:

```bash
mc alias set restored http://localhost:5178 $MINIO_ROOT_USER $MINIO_ROOT_PASSWORD
mc cp --recursive /path/to/media-mirror/ restored/opentranscribe/          # folder mirror
mc cp --recursive mirror/my-mirror-bucket/opentranscribe-media/ restored/opentranscribe/   # S3 mirror, after: mc alias set mirror ...
```

If the database is not recoverable, `python -m app.scripts.reingest_minio` re-registers restored
objects from storage alone (see [Storage recovery](./storage-recovery.md)). Bucket versioning is an
optional, deployment-level extra (`mc version enable <alias>/<bucket>`) that the mirror does not need.

#### Recovery keys travel with the backup

A dump holds AES-256-GCM ciphertext (API keys, watch-source credentials, email passwords, MFA secrets)
whose master key, `ENCRYPTION_KEY`, lives only in `.env`. Restored under a different key, every
encrypted column is permanently undecryptable (see the [backup-completeness audit](./backup-audit.md)).
Each successful scheduled run therefore writes one **recovery companion** beside the dumps, refreshed
every run:

- **Backup encryption on:** `opentranscribe-recovery.env.gpg` holds `ENCRYPTION_KEY`, `JWT_SECRET_KEY`
  and `MINIO_KMS_SECRET_KEY` (when set), encrypted with the dump's passphrase, so the destination alone
  is enough for a full restore. Read it with `gpg -d opentranscribe-recovery.env.gpg`.
- **Backup encryption off:** plaintext keys are deliberately not written beside a plaintext dump.
  `RECOVERY-README.txt` names the keys to preserve elsewhere, with SHA-256 fingerprints (no values),
  and a one-time admin notification warns that the dumps alone are not restorable.

The panel shows a "Recovery keys" status (`included`, `not included`, `error`); a companion failure
never fails the backup.

#### Failure alerting (metrics + notifications)

- A failed run sends a `backup_status` WebSocket notification to every admin with the error; a run that
  succeeds with warnings (prune, snapshot or companion failed) sends a warning.
- Prometheus (backend `/metrics`; see [Monitoring](./monitoring.md)): `backup_last_success_timestamp_seconds`
  (alert on `time() - backup_last_success_timestamp_seconds > 2 * 86400`), `backup_last_status` (1 ok,
  0 failed) and `backup_runs_total{result}`. They are persisted by the run task, so they survive
  restarts.
- The Backups panel shows the full last result.

### Scheduling outside the app

Prefer the in-app scheduler. To schedule from the OS, run the same command. The rotation deletes by
the shared prefix so each dump goes with its `.voiceprints.ndjson` artifact:

```bash
# crontab -e: daily at 02:00, keep 30 days
0 2 * * * cd /opt/opentranscribe && ./opentranscribe.sh backup && find ./backups -name "opentranscribe_backup_*" -mtime +30 -delete
```

For systemd, a `oneshot` service running `opentranscribe.sh backup` from `WorkingDirectory=/opt/opentranscribe`,
triggered by a timer with `OnCalendar=*-*-* 02:00:00` and `Persistent=true`, does the same. Also archive
`.env`, the object store volume and the model cache weekly; see
[What to Back Up](../configuration/data-stores.md#what-to-back-up).
