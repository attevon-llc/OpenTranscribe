---
title: Backup Completeness Audit
description: A store-by-store view of what OpenTranscribe backs up, what you must protect yourself, and how to reach a real 3-2-1 posture
---

# Backup Completeness Audit

This page lists, store by store, what OpenTranscribe backs up **as shipped** and what stays your
responsibility. It complements the how-to in [Backup & Restore](./backup-restore.md): that page tells
you *how* to run a backup; this one tells you *what is and is not protected*.

:::danger[A database backup is worthless without the encryption keys]
OpenTranscribe encrypts secrets (user API keys, the S3 backup secret, watch-source credentials, email
passwords, MFA secrets) into the database using a key that lives in **`.env`, not in the database**.
If you back up the database but lose `.env`, those columns are **permanently undecryptable**, and if
your scheduled backups are gpg-encrypted, the backup itself is unrecoverable without its passphrase.
**Back up `.env` and any gpg passphrase separately from, and as carefully as, the database.** See
[Configuration and secrets](#secrets-gap) below.
:::

## At a glance

| Store | What is protected | What you still have to do |
|---|---|---|
| **PostgreSQL** (users, transcripts, segments, speakers, settings) | In-app scheduled `pg_dump -Fc` with retention and optional gpg, to a local mount or an S3-compatible bucket; manual `./opentranscribe.sh backup [--encrypt]`. `restore` covers plain-SQL and custom-format/S3 artifacts. | Run the restore drill in [Testing Backups](./backup-restore.md#testing-backups); a backup you never restored is a hypothesis. Scheduled backups are off until you enable them. |
| **Media** (uploaded originals, irreplaceable) | The in-app **Media Mirror**: an incremental, never-deleting copy of the media bucket to a mounted folder or an S3-compatible bucket, with failure alerting and metrics. | Off by default: enable it and point it off-host. The mirror is one extra copy; pair it with an offsite one for 3-2-1. |
| **OpenSearch: transcript and chunk indices** | An optional snapshot alongside each dump (`backup.include_opensearch`, on by default). Derived data: rebuildable from PostgreSQL by reindexing. | Nothing; a snapshot only saves reindex time. |
| **OpenSearch: speaker and voiceprint indices** (`speakers_v3` / `speakers_v4`) | `backup` writes a `*.voiceprints.ndjson` artifact beside every dump, and `restore` re-imports it and verifies it against a content digest. | Keep the `.voiceprints.ndjson` file with its dump: it is the **only** copy of the deployment's biometric data, because PostgreSQL stores no embedding vectors. |
| **Configuration and secrets** (`.env`: `ENCRYPTION_KEY`, `JWT_SECRET_KEY`, database and object store credentials; gpg passphrase) | An encrypted scheduled run writes `opentranscribe-recovery.env.gpg` (the essential keys, same passphrase) beside the dumps; an unencrypted run writes a no-secrets `RECOVERY-README.txt` and sends admins a one-time warning. | Keep the gpg passphrase and a copy of `.env` in a password manager or vault, apart from the dumps. |
| **Redis** (Celery broker and cache) | Nothing, by design. Tasks are dispatched acks-late and re-queue after a restart. | Nothing. |
| **Model cache** (several GB of weights) | Nothing, by design: `./opentranscribe.sh download-models` (or `scripts/download-models.sh`) fetches and verifies them again; the engine is not ready until it has. | Back it up only for air-gapped installs. |
| **Backup-failure visibility** | A failed scheduled run sends an admin notification and is recorded in `backup.last_result`; Prometheus exposes `backup_last_success_timestamp_seconds`, `backup_last_status` and `backup_runs_total{result}`. | Alert on staleness, for example `time() - backup_last_success_timestamp_seconds > 2 * 86400`; the monitoring overlay ships a `BackupStale` rule (see [Monitoring](./monitoring.md)). |

## PostgreSQL

The relational store is the authoritative state of the system. The scheduled backup
(`backend/app/services/backup_service.py`) runs `pg_dump --format=custom` from the worker on the
existing `celery-beat` schedule (no host cron), applies grandfather-father-son retention, optionally
gpg-encrypts (AES-256), and writes to a mounted folder or an S3-compatible bucket; the latter already
gets the dump off the host.

`./opentranscribe.sh restore <file>` dispatches on the file's magic bytes: plain SQL or gzip via
`psql`, custom format (what the scheduled and S3 backups produce) via `pg_restore`. Either way it
runs the same confirm, safety-dump, drop-and-recreate and verify sequence, and `--from-s3` fetches an
S3 artifact before anything destructive.

## Media

The database backup does **not** include media: it is a `pg_dump` plus an optional OpenSearch
snapshot. Uploaded audio and video are not rebuildable from anything else, so they are as critical as
PostgreSQL. RAID or a NAS is not a backup: it survives a disk failure, not an accidental or malicious
delete, a bad migration, ransomware, or the loss of the machine.

The Media Mirror covers this. It is a scheduled (celery-beat, database-configured, default off)
**incremental** copy of the media bucket to a separate destination: a mounted folder
(`BACKUP_MIRROR_HOST_PATH`, mounted at `/media-mirror`) or an S3-compatible bucket (encrypted
write-only secret, with a Test Connection button). Objects are compared by size and ETag, so the
nightly delta is small; regenerable prefixes (temporary audio, the `processed-videos` caches) are
excluded; per-object failures never abort a run; a Redis lock prevents overlapping runs. **The mirror
never deletes at the destination**, so a source-side mass delete or ransomware event cannot propagate
into it. Metrics are `media_mirror_last_success_timestamp_seconds` and `media_mirror_runs_total{result}`.
Bucket versioning is an optional extra. Setup and restore:
[Backup & Restore: Media Mirror](./backup-restore.md#media-mirror-in-app-incremental); for a one-off
copy, `mc mirror` per [Backup & Restore: Storage backup](./backup-restore.md#minio--storage-backup).

## OpenSearch

**Transcript and chunk indices** are derived data, rebuildable from PostgreSQL through the reindex
tasks.

**Speaker indices** are the sole copy of the deployment's biometric data. `SpeakerProfile` carries only
`embedding_count` and `last_embedding_update`, and neither `Speaker` nor `SpeakerCluster` has a vector
column (`backend/app/models/speaker.py`). Re-deriving a voiceprint needs the **source media** (which
may have been deleted) plus a GPU re-embed run; it is not a reindex. So:

- `./opentranscribe.sh backup` writes `<dump>.voiceprints.ndjson` (gpg-encrypted alongside an
  encrypted dump) with every speaker document, its index mapping and a content digest. A failed export
  **fails the backup** rather than reporting success.
- `./opentranscribe.sh restore` finds that artifact by name, re-imports it and **verifies** the live
  indices against the digest. A restore that silently comes back with zero voiceprints is treated as
  failed and leaves services stopped. It also reports whether `speaker_profile.embedding_count` agrees
  with what OpenSearch holds.
- `backup.include_opensearch` is on by default; a snapshot that could not run records how many
  voiceprints it left uncovered.

## Configuration and secrets {/* #secrets-gap */}

`ENCRYPTION_KEY` and `JWT_SECRET_KEY` are read from the **environment** (`.env`). The encryption key
derives an AES-256-GCM key per secret (`backend/app/utils/encryption.py`) and protects every sensitive
column in the database:

- user-configured **LLM and ASR API keys**,
- the **S3 backup secret key** (the backup destination's own credential),
- **watch-source** S3 secrets and SMB passwords,
- **email** SMTP, Microsoft 365 and Exchange passwords,
- **MFA** secrets.

The ciphertext lives in the database but the key lives in `.env`, and **a database backup does not
contain the key**. Restore a database onto a new host with a different `ENCRYPTION_KEY` and every
encrypted column is permanently undecryptable: users must re-enter every key and credential. The same
holds for the **gpg passphrase** of encrypted backups: lose it and the backup file is unrecoverable.

What the product writes to help: every successful scheduled run writes a recovery companion beside
the dumps. With backup encryption on, `opentranscribe-recovery.env.gpg` carries `ENCRYPTION_KEY` and
`JWT_SECRET_KEY` (and `MINIO_KMS_SECRET_KEY` when set) under the same passphrase, so the destination is
self-sufficient for a restore. With encryption off, a no-secrets `RECOVERY-README.txt` (key names and
SHA-256 fingerprints) documents what to preserve separately. The **gpg passphrase itself** is the one
secret you must keep off the backup media. See
[Backup & Restore: Recovery keys](./backup-restore.md#recovery-keys-travel-with-the-backup).

## Backup-failure visibility

The scheduled backup records its outcome in `backup.last_result` (status, error, duration), which the
admin Backups page reads. Every failed run, and any success with warnings (a prune, an OpenSearch
snapshot or the recovery companion), sends a `backup_status` WebSocket notification to all admins. The
Prometheus metrics above are persisted by the run task and projected onto `/metrics` at scrape time, so
they survive restarts. See
[Backup & Restore: failure alerting](./backup-restore.md#failure-alerting-metrics--notifications).

## 3-2-1 for OpenTranscribe

The industry baseline is **3-2-1**: **3** copies of your data, on **2** different media, with **1**
copy **offsite**.

| Element | How to satisfy it |
|---|---|
| **3 copies** | (1) live data in PostgreSQL and the object store; (2) the scheduled `pg_dump` plus a media mirror; (3) a second, independent copy of both (the S3 backup destination on a different machine, plus a mirror target). |
| **2 media** | Do not keep every copy on the same RAID array. Use the host volume **and** a different machine, external drive or object store. |
| **1 offsite** | Point the in-app S3 destination, and a media mirror or replica, at a bucket on a **different machine or provider**, so a fire, theft or ransomware event on the primary host cannot take the backups with it. |

3-2-1 covers your *data*, not the **encryption keys** that make it usable. Back up `.env`
(`ENCRYPTION_KEY` and `JWT_SECRET_KEY`) and any gpg passphrase alongside your 3-2-1 strategy, in a
separate secure location. A perfect 3-2-1 of an undecryptable database is still total data loss.
