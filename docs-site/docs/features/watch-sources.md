---
title: Watch Sources (Auto-Import)
---

# Watch Sources (Auto-Import)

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
