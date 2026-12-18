---
---

# Watch Sources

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

S3 and SMB need no special startup — just the connection details below. By default they may point
at private or LAN addresses (a NAS is the normal case). An operator who wants S3 and SMB sources
limited to publicly reachable hosts sets `WATCH_ALLOW_PRIVATE_ENDPOINTS=false` in `.env`; a source
that targets an internal address is then refused when it is saved or tested. In both modes a
source that points at a cloud instance-metadata address (for example `169.254.169.254` or
`metadata.google.internal`) is refused, and the server name must resolve in DNS when the source is
checked: an SMB server known only by its NetBIOS name needs a DNS entry or its IP address.

## Adding a watch source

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

A local folder can also be watched for filesystem events, so a new recording is picked up
seconds after it lands instead of at the next scan. An administrator turns on **Allow
file-system event watching** in Global Settings; each local source then gets a **Use instant file-system
events (local only)** checkbox.

The source card shows which method is actually in use, so this is never a silent promise:

| Badge | Meaning |
| --- | --- |
| **FS events** | Native OS notifications — the fastest path. |
| **FS polling** | The folder is re-checked every few seconds instead. This is normal and expected on a NAS/network share, and on Docker Desktop for macOS or a Windows drive, where the operating system does not forward change notifications into the container. |
| **Watch failed** / **Watch unavailable** | The watcher could not start; hover for the reason. |
| **Every N min** | Nothing is watching — the scheduled scan is the only mechanism. |

The scheduled scan keeps running in every case, so imports still happen even if watching is
unavailable.

## Per-file history: what a source imported, skipped, or failed on

Click **Files** on a source card to open its import history. Each row is a *tracking record* —
what the scanner observed at a path — not a library file:

| Column | What it tells you |
| --- | --- |
| **File** | The file name; hover for its full path in the source. An imported row links straight to the library entry it produced. |
| **Status** | `Imported`, `Error`, a `Skipped — …` variant, or a multipart state. |
| **Reason** | The error message, or a plain-language skip reason (already in your library, too old, unsupported type…). |
| **Attempts** | How many import attempts failed. On a row waiting for multi-part siblings this column reads **scans waited** instead — it is a different counter, not a failure count. |
| **First seen** | When the scanner first observed the file. |

Use the search box to find a file by name and the status dropdown to narrow the list; both
filter on the server, so they work on a source tracking thousands of files.

### Retrying a file

**Retry** re-queues a file for import. It is available on failed and skipped rows, and is the
only way to bring back a file that was skipped — a skipped record is otherwise final, so
fixing the underlying problem alone would never re-import it. Retry is deliberately not
offered on a file that already imported (that would duplicate it), on one currently in flight,
or on a part already folded into a stitched recording.

:::info[Retry queues; it does not import immediately]
The row moves to **Pending** and a scan is requested. That scan may wait behind one already
running, may not reach your file if a lot is queued ahead of it (see **Max imports per scan**),
and can only re-import a file still present in the source. The list refreshes itself as soon as
a scan finishes, so the real outcome replaces **Pending** on its own — you do not need to
reload.
:::

Select several rows to **Retry selected** or **Delete selected** in one go. A batch reports per
file, so if one row is refused the rest still proceed.

### Deleting a record

**Delete record** removes only the tracking row. The file stays in the source and anything
already imported stays in your library; the next scan simply re-checks the file. Use it to
clear noise, not to delete media.

## Email notifications (experimental)

:::warning[Experimental]
Email delivery has not yet been verified against a live provider. Test before relying on it.
:::

Super admins create the email configurations (SMTP, Microsoft 365, Exchange) under **Settings → Watch Sources → Email Notifications**; setup for each provider is in [Email delivery](../authentication/email-delivery.md). Use **Test** on a saved configuration to check its connection.

Click **Notifications** on a source card to attach a configuration to a source you own; you do not need to be a super admin. Per link, set:

- **Notify on a successful scan** and **Notify when a scan has errors**, evaluated per scan, not per file.
- **Additional recipients**, a comma-separated list sent in addition to the configuration's own recipients.

The panel warns when a link would send nothing (both options off, a disabled configuration, or no recipients). Deleting a configuration detaches it from every source.

## Admin: global settings

The Global Settings panel and the email configurations above need the **super_admin** role. Managing your own watch sources is unaffected. Super admins see a **Global Settings** panel:

- **Watch Sources enabled** — master on/off.
- **File stability wait (seconds)** — files modified within this many seconds are treated as
  "still being written" and skipped until the next scan (default 30).
- **Max imports per scan** — bounds how many files one scan imports at once.
- **Allow file-system event watching** — lets local sources opt into near-instant pickup. When
  enabled, two more controls appear:
  - **Watch method** — *Automatic* (default) checks whether the operating system really
    delivers change notifications for each folder and quietly switches to periodic re-checking
    when it does not. *Native events only* / *Polling observer only* force one method; *Off*
    disables watching entirely.
  - **Fallback sweep interval (seconds)** — how often a folder is re-checked when native events
    are unavailable. Lower means faster pickup; raise it for very large or network folders.

All of these are stored in the database and take effect on the next scan — no restart.

## Troubleshooting

- **No "Local Folder" option** — start the stack with `--with-watch` and set `WATCH_HOST_PATH`.
- **A just-copied file wasn't imported** — it's within the file-stability window; it will be
  picked up on the next scan.
- **A file shows "skipped (duplicate)"** — the same content already exists in your library, in
  another source, or under a different name in **this** source. Open **Files** on the card to
  see which. If it really is content you want, **Retry** it after removing the copy that is
  shadowing it.
- **I retried a file and nothing happened** — retry queues the file; the scan it requests may be
  waiting behind one already running, or the file may be beyond **Max imports per scan** for
  this pass. Leave the Files list open: it refreshes when a scan completes.
- **A retried file goes straight back to "skipped — too old"** — the source still limits imports
  by age. Clear **Skip files older than** on the source, then retry again; the Files list warns
  about this on the row.
- **I attached an email configuration but receive nothing** — check the warnings in the
  **Notifications** panel: both notify options may be off, the configuration may be disabled, or
  neither the configuration nor the link may name a recipient.
- **A source shows "FS polling" instead of "FS events"** — expected on network shares and on
  Docker Desktop for macOS/Windows: the host does not forward change notifications into the
  container, so the folder is re-checked on a short interval instead. Hover the badge for the
  exact reason.
- **A local source shows "Every N min" although the box is ticked** — nothing is watching it.
  Check that the stack was started with `--with-watch` (celery-beat needs the folder mounted
  too) and look at `./opentr.sh logs celery-beat`.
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
