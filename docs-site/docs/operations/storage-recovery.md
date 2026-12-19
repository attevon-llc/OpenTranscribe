---
title: Storage Recovery
description: Rebuild the database from surviving object-storage media when the database is lost but the object storage is intact
---

OpenTranscribe keeps your **media** in object storage (the bundled Silo store, or your own S3; see
[Object storage](./object-storage.md)) and all the **derived data** — transcripts, segments, speakers, search indices — in
PostgreSQL and OpenSearch. If you ever lose the database but the media in the object store
survives, you can **rebuild the catalog in place** without re-downloading or
re-uploading a single file.

:::info[When you'd use this]
- A database volume was deleted, corrupted, or restored from a stale backup, but the media bucket is intact.
- You're migrating to a fresh database and want to re-attach existing media.
- Restoring a Postgres backup is always the **first** choice (it preserves transcripts, speakers, and edits). Storage recovery is for when no good database backup exists — it re-derives everything by reprocessing the media.
:::

## How it works

The re-ingestion tool scans the `media/<user_id>/` prefix of the media bucket and,
for every media object there that has **no** corresponding `MediaFile` row, creates one
whose `storage_path` points at the **existing object key**. Nothing is copied
or moved — the new row simply re-attaches to the bytes already in the bucket.
Each recovered file then flows through the normal processing pipeline
(transcription, diarization, indexing), so the transcripts and search data are
rebuilt from the source media.


:::warning[Only the `media/` prefix is scanned]
URL and yt-dlp imports store their originals as `media/<user_id>/<uuid>.<ext>`, which this tool
recovers. Files uploaded through the browser and files imported by watch sources are stored
under `user_<id>/file_<id>/<filename>` instead, and the tool does **not** look there. After a
database loss, those originals are still in the bucket (and in the [Media Mirror](./scheduled-backups.md#media-mirror-in-app-incremental),
if enabled) but have to be restored from a database backup rather than re-registered by this
command. Run `--dry-run` first and compare its count with what the bucket holds.
:::

It is **idempotent**: objects already referenced by a row are skipped, so the
command is safe to run more than once (for example, to pick up files added
since the last run).

## Running it

Run inside the backend container so it reaches the configured object store and
PostgreSQL:

```bash
./opentranscribe.sh shell backend      # a git checkout: ./opentr.sh shell backend
# then, in the container:
python -m app.scripts.reingest_minio [--dry-run] [--limit N] \
    [--user-email admin@example.com] [--no-dispatch] [--throttle N]
```

| Flag | Effect |
|------|--------|
| `--dry-run` | Report what would be registered; create no rows, dispatch nothing. Always start here. |
| `--limit N` | Register at most `N` new files (useful for a staged recovery). |
| `--user-email` | Owner for the recovered files (default `admin@example.com`). |
| `--no-dispatch` | Register + fingerprint only; don't fire the processing pipeline (you can reprocess later from the UI). |
| `--throttle N` | Sleep `N` seconds between dispatches. Default `0` — the single GPU worker serializes the transcription queue anyway, so a throttle only paces the CPU-side thumbnail/preprocess fan-out. |

A typical recovery:

```bash
# 1. See what would happen
python -m app.scripts.reingest_minio --dry-run

# 2. Recover a small batch first to confirm the pipeline is healthy
python -m app.scripts.reingest_minio --limit 5

# 3. Recover everything
python -m app.scripts.reingest_minio
```

Recovered files get a real content fingerprint (imohash), so the normal
duplicate-detection layers keep working and a later manual upload of the same
media won't create a second copy.

## YouTube metadata recovery (optional)

For media originally imported from YouTube, the surviving
`user_<id>/youtube_<VIDEO_ID>/` thumbnail prefixes preserve the original
video IDs even though the title/description linkage lived in the lost database.
Two Celery tasks help recover what they can **without re-downloading any
video** (so there's no risk of rate-limiting or IP blocks):

- `recovery.youtube_metadata_fetch` — fetches title/duration per surviving
  video ID via metadata-only requests (rate-limited, ~1 every 5 s, resumable
  via a sidecar object in the object store).
- `recovery.youtube_metadata_backfill` — re-attaches titles to recovered files
  by matching on duration (±2 s, unique-match-only in both directions, so an
  ambiguous match is left untitled rather than mistitled).

Run them by hand from a shell in a worker container (`./opentr.sh shell celery-worker`), fetch first
and backfill second. `<USER_ID>` is the owner's numeric user id:

```bash
celery -A app.core.celery call recovery.youtube_metadata_fetch --args='[<USER_ID>]'
celery -A app.core.celery call recovery.youtube_metadata_backfill --args='[<USER_ID>]'
```

`recovery.youtube_metadata_fetch` also takes an optional `limit` (the second argument) to stop after
that many video ids and resume on the next run.

:::note[Honest expectation]
Durations collide on a large library, so duration-matching auto-titles only the
files with distinctive lengths. Everything else is recovered and processed with
its object-key filename as a placeholder title — lossless, just unlabelled.
:::

## Repair shortened durations

Before the #969 fix, a transcript's speech extent could overwrite a file's container duration. A
`super_admin` repairs those rows with `POST /api/admin/media-duration-backfill`. It is a dry run by
default (`dry_run=true` reports what would change and writes nothing); pass `dry_run=false` to apply
it. The repair never lowers a duration, skips quarantined and legal-hold files, and re-indexes every
file it changes so search filters and result cards show the restored length.

## Preventing the loss in the first place

Storage recovery is a safety net, not a substitute for backups. Pair it with:

- **[Scheduled database backups](./scheduled-backups.md#automated-backups-in-app-recommended)** — the in-app, no-cron backup system (local folder or off-host S3 bucket).
- **[Fresh / isolated deployments](./fresh-deployments.md)** — never experiment against live data; a checkout's `./opentr.sh data-paths` shows exactly which host paths hold live data, and live-data marker files guard the bind mounts against accidental cleanup.
