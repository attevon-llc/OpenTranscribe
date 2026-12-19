
# Watch Sources

![/settings > Watch Sources: Source cards with status badges](/img/screenshots/settings/watch-sources-list.png)

This guide walks through setting up automatic media import from a local folder, an S3 bucket,
or an SMB share. For a conceptual overview see [Watch Sources (feature)](#watch-sources-auto-import).

## Before you start: mounting a local folder

Local-folder watching is the only part that needs a deployment step, because the container must
be able to see the folder. Start the stack with the watch overlay and point it at your host
folder:

```bash
# WATCH_HOST_PATH is the only variable the local-folder mount needs.
WATCH_HOST_PATH=/path/to/your/media ./opentr.sh start dev --with-watch
```

This mounts your host folder to `/watch` inside the containers and creates it if needed. Set
`WATCH_HOST_PATH` in your `.env` to make it permanent. If you start **without** `--with-watch`,
the **Local Folder** type is hidden and only S3 and SMB sources are available (those need no
mount).

S3 and SMB need no special startup. They may point at private or LAN addresses by default; set
`WATCH_ALLOW_PRIVATE_ENDPOINTS=false` in `.env` to limit them to public hosts. Cloud metadata
addresses are always refused, and the server name must resolve in DNS (an SMB server known only by
NetBIOS name needs a DNS entry or its IP).

![/settings > Watch Sources: Source cards with status badges](/img/screenshots/settings/watch-sources-list.png)

## Adding a watch source

![Watch Sources > Add source: Connection step](/img/screenshots/settings/watch-sources-add.png)
Open **Settings → Watch Sources** and click **Add Watch Source**. The editor is a short wizard;
use **Next** / **Back** to move through the steps so nothing gets missed.

### Step 1 — Connection

Give the source a **Name**, choose a **Source Type**, and fill in the connection fields:

- **Local Folder** — use **Browse** to pick a subfolder under the mount (or leave the path
  blank to watch the whole mount). Optional **Delete originals after import** removes each file
  from the folder once it has been imported successfully.
- **S3 Bucket** — endpoint URL (leave blank for AWS), bucket, optional prefix, region, access
  key ID, secret access key, and whether to use SSL/TLS. Works with MinIO, Backblaze B2, and
  Wasabi by setting the endpoint URL.
- **SMB Share** — server, share, path, username, password, optional domain, and port (445).

Click **Test Connection** (available once the source is saved) to confirm OpenTranscribe can
reach it.

### Step 2 — Processing

- **Scan interval (minutes)** — how often this source is polled.
- **Skip files older than (days)** — only import files modified within this window. For
  example, set `30` to add a large archive folder but only process the last month. Leave it
  blank to import all ages.
- **File extensions** — comma-separated (e.g. `.mp4,.mp3`). Leave blank for all files; every
  file is still validated, so only real audio/video is imported.
- **Scan subfolders recursively**, and **Transcribe automatically on
  import** (turn this off to import without running transcription yet).

### Step 3 — Advanced (multi-part stitching)

If recordings arrive split into parts because a connection dropped (e.g.
`meeting_P001.mp4`, `meeting_P002.mp4`), enable **Stitch multi-part recordings**. The default
part-name pattern matches a `_P###` suffix; use the built-in tester to check a filename. You
can also set the time window for grouping parts and how many scans to wait for missing parts.

### Step 4 — Organize

Optionally choose **Tags** and **Collections** to apply to every imported file. Pick from
existing ones or type a new name to create it. Use **Enabled** to turn the source on.

Click **Save**. The new source appears as a card showing its type, last-scan status, and live
counts (imported / skipped / errors).

## Running scans

Sources scan automatically on their interval. To import right away, click **Scan Now** on a
source card.

### Near-instant pickup (local folders)

With **Allow file-system event watching** on (Global Settings), each local source gets a **Use instant
file-system events (local only)** checkbox, and its card badge shows what is really in use:
**FS events** (native, fastest), **FS polling** (re-checked every few seconds; normal on a NAS or
Docker Desktop, which do not forward change events), **Watch failed** / **Watch unavailable** (hover
for the reason) or **Every N min** (only the scheduled scan runs). The scheduled scan always keeps
running.

## Per-file history: what a source imported, skipped, or failed on

Click **Files** on a source card to open its import history. Each row is a tracking record of what
the scanner saw at a path: **File** (hover for the full path; imported rows link to the library entry),
**Status** (`Imported`, `Error`, a `Skipped` variant or a multipart state), **Reason** (error or
plain-language skip reason), **Attempts** (failed attempts, or **scans waited** for a multi-part row)
and **First seen**. The search box and status dropdown filter on the server, so they work on sources
tracking thousands of files.

{/*shot: watch-sources-history*/}

### Retrying a file

**Retry** re-queues a failed or skipped file; it is the only way to bring back a skipped file. It is not
offered for a file that already imported, one in flight, or a part folded into a stitched recording.
The row moves to **Pending** and a scan is requested; the list refreshes itself when the scan ends.
Select several rows to **Retry selected** or **Delete selected**; each file is reported separately.

### Deleting a record

**Delete record** removes only the tracking row. The file stays in the source and anything
already imported stays in your library; the next scan simply re-checks the file. Use it to
clear noise, not to delete media.

## Email notifications (experimental)

:::warning[Experimental]
Email delivery has not been verified against a live provider. Test before relying on it.
:::

Super admins create email configurations (SMTP, Microsoft 365, Exchange) under
**Settings > Watch Sources > Email Notifications**; see [Email delivery](../authentication/email-delivery.md). Any source
owner can click **Notifications** on a card to attach one and set **Notify on a successful scan**,
**Notify when a scan has errors** and **Additional recipients**. The panel warns when a link would
send nothing.

## Admin: global settings

Super admins see a **Global Settings** panel (stored in the database, effective on the next scan):

![Watch Sources > Global settings: Controls](/img/screenshots/settings/watch-sources-global-settings.png)

- **Watch Sources enabled**: master switch.
- **File stability wait (seconds)**: files modified more recently are skipped until the next scan (default 30).
- **Max imports per scan**: bounds one scan.
- **Allow file-system event watching**: enables near-instant pickup for local sources, and shows **Watch method** (*Automatic*, *Native events only*, *Polling observer only*, *Off*) and **Fallback sweep interval (seconds)**.

## Troubleshooting

- **No "Local Folder" option** — start the stack with `--with-watch` and set `WATCH_HOST_PATH`.
- **A just-copied file wasn't imported** — it's within the file-stability window; it will be
  picked up on the next scan.
- **A file shows "skipped (duplicate)"** — the same content already exists in your library, in
  another source, or under a different name in **this** source. Open **Files** on the card to
  see which. If it really is content you want, **Retry** it after removing the copy that is
  shadowing it.
- **I retried a file and nothing happened**, or it goes straight back to "skipped, too old": retry only queues the file. The scan may be waiting behind another or beyond **Max imports per scan**; clear **Skip files older than** if the age filter is the cause.
- **I attached an email configuration but receive nothing**: check the warnings in the **Notifications** panel.
- **Connection test fails** — re-check credentials, endpoint/SSL (S3), and that the server/path
  is reachable from the container network.

## Watch Sources (Auto-Import)

Watch Sources automatically import and transcribe new media as it appears in a location you point
OpenTranscribe at. New files are copied into its storage and run through the full pipeline without
anyone uploading them by hand. Originals on remote sources are never moved or deleted; a local
folder can optionally delete files after import if you ask it to.

## Source types

| Type | Backed by | Typical use |
|------|-----------|-------------|
| **Local Folder** | A directory mounted into the container | A NAS share or a drop folder on the server |
| **S3 Bucket** | `boto3` (AWS S3, MinIO, Backblaze B2, Wasabi and other S3-compatible stores) | Cloud object storage, on-prem MinIO |
| **SMB Share** | `smbprotocol` (SMB2/3) | Windows and NAS CIFS shares |

## Highlights

- **Polling.** Each enabled source is scanned on its own interval (default 15 minutes), or on demand
  with **Scan Now**. Changes take effect on the next scan with no restart.
- **Three-layer deduplication** against the same source, your other sources and your whole library.
- **Age filter.** "Skip files older than (days)" limits an import to recent recordings.
- **Validation and stitching.** Only real audio and video is imported, and recordings split by a
  dropped connection can be rejoined into one file before transcription.
- **Notifications (experimental).** Scan-summary email via SMTP, Microsoft 365 or Exchange.

:::warning[Email notifications are experimental]
Email delivery has not been verified against a live mail provider. Test your setup before relying
on it for production alerts.
:::

Sources are managed under **Settings, Watch Sources**. Each user manages their own sources;
a super admin also gets the shared email configurations and global settings.

- Setup, scans, per-file history and troubleshooting: [Watch Sources user guide](../user-guide/watch-sources.md).
- Architecture and internals: [Watch Sources developer guide](../developer-guide/watch-sources.md).
