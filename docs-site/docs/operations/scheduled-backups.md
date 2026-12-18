---
title: "Scheduled backups, media mirror and alerts"
description: "Scheduled backups, media mirror and alerts"
---

Part of [Backup & Restore](./backup-restore.md).

### Automated Backups (in-app, recommended)

OpenTranscribe ships a **built-in scheduled-backup system** that runs on the
stack's existing `celery-beat` service — no host cron, no systemd timer, and
no shell scripting. Everything is configured in the admin UI under
**Settings → Data & Storage → Database Backups** and stored in the database, so
schedule changes take effect with no restart.

Start the stack with the backup overlay so a destination is mounted:

```bash
# Mounts BACKUP_HOST_PATH (default ./backups) to /backups in the backend + worker
./opentr.sh start dev --with-backup
```

On a **production install** (`./opentranscribe.sh`, which has no `--with-*` flags), set
`BACKUP_OVERLAY_ENABLED=true` in `.env` instead — it selects the same
`deploy/compose/docker-compose.backup.yml` overlay. Left commented out by default, since the overlay also
sets `path.repo` on the OpenSearch service and so recreates that container on the next
`start`/`update`.

Then, in the admin UI:

- **Enable** scheduled backups and set a **cron schedule** (default `0 3 * * *` — 03:00 daily, UTC).
- Choose a **destination**:
  - **Local folder** — the mounted `/backups` path (set via `BACKUP_HOST_PATH`).
  - **S3-compatible bucket** — any AWS S3 / MinIO / Backblaze-style endpoint. Provide endpoint URL, region, bucket, prefix, and access/secret keys. The secret is encrypted at rest (AES-256-GCM) and never returned by the API; a **Test Connection** button validates it. This lets backups land **off the host machine** entirely.
- Set **GFS retention** (grandfather-father-son: daily / weekly / monthly counts; default 7 / 4 / 12).
- Optionally enable **gpg encryption** (provide a passphrase file path). `gnupg` is installed
  in the production image (`Dockerfile.prod`) — this was fixed by
  [issue #604](https://github.com/attevon-llc/OpenTranscribe/issues/604).
- Use **Run Now** to take an immediate backup and see the last result.

Under the hood: a lightweight `backup.check_schedule` beat task fires every few
minutes, evaluates the DB-stored cron against the last run, and dispatches
`backup.run`, which executes `pg_dump --format=custom` directly from the worker
(the backend image ships `postgresql-client`), optionally gpg-encrypts, uploads
to the chosen destination, and prunes old backups by the GFS policy. If the
destination isn't mounted/reachable the task records a clear status and never
crashes.

:::tip[Off-host backups]
For real disaster resilience, point the destination at an **S3-compatible
bucket on a different machine or provider** — a host failure then can't take
your backups with it. The bucket can be your own MinIO on another box.
:::

Restore an in-app backup with the same `./opentranscribe.sh restore` command as any other backup —
see [Restoring a custom-format (-Fc) or scheduled-backup dump](./restore.md#restoring-a-custom-format--fc-or-scheduled-backup-dump)
below. For an S3 destination, fetch the artifact first with `--from-s3` — see
[Restoring an S3-destination backup](./restore.md#restoring-an-s3-destination-backup).

#### OpenSearch snapshots (optional)

The in-app scheduler also takes an OpenSearch snapshot alongside each
`pg_dump`. It is **on by default**; the toggle is in the admin UI under **Settings → Data & Storage → Database Backups → "Include
OpenSearch snapshot"**. The transcript and chunk indices are **rebuildable from
PostgreSQL**, so for them the snapshot only saves reindex time. The speaker
indices (`speakers_v3` / `speakers_v4`) are not rebuildable: the snapshot is the only
scheduled copy of those voiceprints, and the run records how many it covered. A
snapshot that could not run records how many voiceprints it left uncovered.

How it works:

- The snapshot runs **only after a successful database dump** and its outcome is
  **independent of the dump** — a snapshot failure never fails the backup. The
  result panel shows a separate "OpenSearch snapshot" status (`ok` / `skipped` /
  `unsupported` / `error`).
- Snapshots use a filesystem (`fs`) repository named `opentranscribe_backup`.
  OpenSearch only permits `fs` repositories whose location is in its
  **`path.repo` allow-list**, so the path must be configured on the OpenSearch
  container. The `--with-backup` overlay does this automatically: it sets
  `path.repo` on the OpenSearch service and bind-mounts
  `BACKUP_HOST_PATH/opensearch-snapshots` into it, so snapshots land beside the
  `.dump` files.
- Snapshot names share the `opentranscribe-YYYYMMDD-HHMMSS` stem of the dumps and
  are pruned by the **same GFS retention** policy.

**Requirement:** start the stack with the backup overlay so `path.repo` is
allow-listed:

```bash
./opentr.sh start dev --with-backup
```

On a production install, `BACKUP_OVERLAY_ENABLED=true` in `.env` selects the same overlay
(see above).

If you enable "Include OpenSearch" **without** the overlay, the feature degrades
gracefully: the database dump still succeeds and the OpenSearch status is recorded
as `unsupported` with a message that `path.repo` is not configured.

**Restoring** an OpenSearch snapshot (only needed if you want to skip a reindex):

```bash
# List snapshots in the repository
curl -s "http://localhost:5180/_snapshot/opentranscribe_backup/_all" | python3 -m json.tool

# Close affected indices, then restore a specific snapshot
curl -X POST "http://localhost:5180/_snapshot/opentranscribe_backup/opentranscribe-20260607-030000/_restore?wait_for_completion=true"
```

:::note[S3 destination + snapshots]
The shipped OpenSearch image does **not** include the `repository-s3` plugin, so
OpenSearch snapshots always use the local `fs` repository — even when the database
dump destination is an S3 bucket. (The `.dump` files still go to S3; only the
OpenSearch snapshots stay on the `fs` repo path.) Adding the `repository-s3` plugin
to register an `s3` snapshot repository is a possible future enhancement.
:::

:::info[MinIO media mirroring]
The uploaded **media files** (MinIO objects) are covered by the in-app
[Media Mirror](#media-mirror-in-app-incremental) — a separate scheduled,
incremental, never-deleting copy of the media bucket with its own destination.
:::

#### Media Mirror (in-app, incremental)

The database dump protects your *metadata*; the **Media Mirror** protects the
**irreplaceable media originals** — the audio/video files in MinIO that cannot be
rebuilt from anything else. It incrementally copies the media bucket to a second
location on its own schedule, using the same celery-beat infrastructure as the
database backup. **Default OFF** — enable it in the admin UI under
**Settings → Data & Storage → Database Backups → Media Mirror**.

What it copies:

- **Included**: uploaded originals (`user_*/file_*/…`), URL-imported originals (`media/<user>/…`), thumbnails, and speaker
  avatars — everything irreplaceable in the media bucket.
- **Excluded**: regenerable data — preprocessed temp audio (`temp/…`) and,
  defensively, the `derived/` / `bulk/` cache prefixes. (Subtitle-embedded videos
  and export zips live in the separate `processed-videos` cache bucket, which is
  never mirrored — it rebuilds on demand.)

How it works:

- **Incremental**: objects are compared by **size plus ETag** (ETags participate
  only when both sides carry a comparable single-part checksum); up-to-date objects
  are skipped, so the steady-state nightly delta for write-once media is tiny. The
  first run copies everything and can take hours for a large library — a Redis lock
  guarantees runs never overlap, and per-object failures never abort a run (failed
  objects are retried on the next pass).
- **The mirror NEVER deletes.** Files removed from the source bucket — by a
  fat-fingered bulk delete, a bad migration, or ransomware — **remain in the
  mirror** until you remove them yourself. This is an explicit, tested invariant:
  the destination interface has no delete operation at all. The trade-off is that
  the mirror grows monotonically; prune it manually if you need the space back.
- **Separate destination** from the database dumps (a media mirror is large and
  often lives on different storage):
  - **Local folder** — start the stack with the backup overlay
    (`./opentr.sh start dev --with-backup`, or `BACKUP_OVERLAY_ENABLED=true` in `.env` on a
    production install), which mounts
    `BACKUP_MIRROR_HOST_PATH` (default `./media-mirror`) to `/media-mirror` in the
    backend + download-worker containers. Point it at a NAS mount, external drive,
    or any second disk.
  - **S3-compatible bucket** — any AWS S3 / MinIO / Backblaze-style endpoint on
    **another machine or provider** for a true off-host copy. The secret key is
    encrypted at rest (AES-256-GCM, write-only, never returned by the API) with a
    Test Connection button — the same pattern as the dump destination.
- **Schedule** is a DB-stored cron (default `30 3 * * *` — 03:30 daily, offset from
  the 03:00 database dump); a configurable **throttle** (ms of sleep per object)
  caps I/O pressure on shared disks. The run executes on the **download** worker
  (bulk network I/O), never the GPU worker.
- **Observability** (same pattern as the [failure alerting](#failure-alerting-metrics--notifications)
  below): a failed run sends a `media_mirror_status` WebSocket notification to every
  admin (clean successes are silent); Prometheus exposes
  `media_mirror_last_success_timestamp_seconds`, `media_mirror_last_status`,
  `media_mirror_runs_total{result}`, and per-outcome object counts
  (`media_mirror_last_run_objects{outcome="copied"|"skipped"|"failed"|"excluded"}`).
  The panel shows the last result (objects copied/skipped/failed, bytes, errors)
  and a **Run Now** button.

**Restoring from the mirror.** The mirror preserves the bucket's key layout
(`user_<id>/file_<id>/…`, `media/<user>/…`), so restoring is a straight copy back:

```bash
# Folder mirror → restore into a (new) MinIO with mc
mc alias set restored http://localhost:5178 $MINIO_ROOT_USER $MINIO_ROOT_PASSWORD
mc cp --recursive /path/to/media-mirror/ restored/opentranscribe/

# S3 mirror → bucket-to-bucket copy
mc alias set mirror https://mirror-endpoint MIRROR_KEY MIRROR_SECRET
mc cp --recursive mirror/my-mirror-bucket/opentranscribe-media/ restored/opentranscribe/
```

Restore the database dump from the same point in time first, then the media; the
`MediaFile` rows reference objects by these same keys. If the database is *not*
recoverable, `python -m app.scripts.reingest_minio` can re-register restored
objects from storage alone (see the storage-recovery runbook).

:::note[Bucket versioning (optional, deployment-level)]
The never-delete mirror already protects against source-side deletion. S3/MinIO
**bucket versioning** on the source or mirror bucket is an optional *extra* —
it turns overwrites/deletes into recoverable versions at near-zero steady-state
cost for write-once media — but it is a deployment-level choice (enable it with
`mc version enable <alias>/<bucket>`), **not required** by the mirror and not
managed by OpenTranscribe.
:::

#### Recovery keys travel with the backup

A `pg_dump` contains AES-256-GCM **ciphertext** — user API keys, watch-source
credentials, email passwords, MFA secrets — whose master key (`ENCRYPTION_KEY`)
lives only in `.env`. Restore a dump onto a host with a different key and every
encrypted column is **permanently undecryptable** (see the
[backup-completeness audit](./backup-audit.md)). Each successful scheduled run
therefore writes a **recovery companion** into the destination, beside the dumps:

- **Backup encryption ON** — `opentranscribe-recovery.env.gpg`: the essential env
  keys (`ENCRYPTION_KEY`, `JWT_SECRET_KEY`, and `MINIO_KMS_SECRET_KEY` when set),
  gpg-symmetric-encrypted with the **same passphrase** as the dumps. Your gpg
  passphrase (kept in a password manager, never on the backup media) then unlocks
  both the dump and its keys — the destination alone is sufficient for a full
  restore. To recover the keys: `gpg -d opentranscribe-recovery.env.gpg`.
- **Backup encryption OFF** — plaintext keys are deliberately **not** written next
  to a plaintext dump. Instead a `RECOVERY-README.txt` names the keys you must
  preserve separately, with SHA-256 fingerprints (no values) so a restore drill can
  verify the keys you saved match the ones that wrote the data. A **one-time admin
  notification** also warns that the dumps alone are not restorable.

There is exactly **one companion per destination**, refreshed on every successful
run — the keys must match the *current* database ciphertext, so an always-current
copy is the correct semantic. The last-run panel in the admin UI shows a
"Recovery keys" status (`included` / `not included` / `error`); a companion failure
never fails the backup itself.

#### Failure alerting (metrics + notifications)

A silently failing backup is worse than none. Every recorded run is surfaced
proactively:

- **Admin notifications** — a failed run (pg_dump error, unmounted destination,
  unreachable bucket) sends a `backup_status` WebSocket notification to every
  admin with the persisted error message. A run that succeeds **with warnings**
  (retention pruning failed, OpenSearch snapshot failed, recovery companion
  failed) sends a warning notification — the dump itself is still recorded as
  successful.
- **Prometheus metrics** (scraped from the backend's `/metrics`; see
  [Monitoring](./monitoring.md)):
  - `backup_last_success_timestamp_seconds` — Unix time of the last successful
    run (0 = never). Alert on staleness:
    `time() - backup_last_success_timestamp_seconds > 2 * 86400`.
  - `backup_last_status` — 1 = last run succeeded, 0 = failed.
  - `backup_runs_total{result="success"|"failure"}` — cumulative run counter.

  The backup executes in a Celery worker, so these are persisted to the database
  by the run task and projected onto the API's collectors at scrape time — they
  survive backend restarts.
- **Admin UI** — the Backups panel shows the full last result, including the
  error message, prune warnings, OpenSearch snapshot status, and the recovery
  companion status.

### Scheduling outside the app

Prefer the in-app scheduler above. If you schedule from the OS instead, run the same command; the
rotation line deletes by the shared prefix so each dump goes together with its
`.voiceprints.ndjson` artifact, which must never be separated from it:

```bash
# crontab -e: daily at 02:00, keep 30 days
0 2 * * * cd /opt/opentranscribe && ./opentranscribe.sh backup && find ./backups -name "opentranscribe_backup_*" -mtime +30 -delete
```

For systemd, a `oneshot` service with `WorkingDirectory=/opt/opentranscribe` and
`ExecStart=/opt/opentranscribe/opentranscribe.sh backup`, triggered by a timer with
`OnCalendar=*-*-* 02:00:00` and `Persistent=true`, does the same job
(`systemctl enable --now <name>.timer`; `systemctl list-timers` shows the next run). A weekly job
that also archives `.env`, the object store volume and the model cache (see the sections below) gives
you the full set described in [What to Back Up](../configuration/data-stores.md#what-to-back-up).
