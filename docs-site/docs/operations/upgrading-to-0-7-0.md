---
title: Upgrading to 0.7.0
description: Upgrading an existing 0.6.x install to 0.7.0, the release that brings the Rust engine, live transcription, on-demand playback and bring-your-own-model. What to do first, the removed settings, the one-way voiceprint upgrade and the changes that need your attention.
---

0.7.0 moves the speech and media work from Python into a Rust service, the **engine**
(`ot-engine`), and adds live transcription, on-demand playback, per-task model connections and
transcript import. The routine is the usual one (back up, update; the `migrate` step brings the
database up to date), with these things to know first:

1. **The voiceprint upgrade is one-way**; the only way back is the backups you take now
   ([Voiceprint upgrade](./voiceprint-upgrade.md#voiceprint-upgrade)).
2. **Upgrade with the 0.7.0 manager, not your 0.6.x script** ([below](#upgrade-from-06x-with-the-070-manager)).
3. **The engine needs its models provisioned**; files stay in processing until they are.
4. **Some settings are gone** ([Removed settings](./upgrading-to-0-7-0-removed-settings.md)).
5. **A GPU install needs NVIDIA driver 570 or newer**, and the database migrates from v457 (0.6.1) to this release's head in one step.
6. **The native Windows installer is gone** ([below](#native-windows-installer-removed-breaking)).

Everything else is in the [changelog](https://github.com/davidamacey/OpenTranscribe/blob/master/CHANGELOG.md).

## Do this first

### Native Windows installer removed (breaking)

Windows installs now go through [WSL 2](../installation/windows-wsl.md). **If you used the old installer, do not uninstall it yet:** its uninstaller, run from "Add or Remove Programs", deletes your data volumes and images without asking. [Back up first](../installation/windows-wsl.md#coming-from-the-old-windows-installer).

### Before you upgrade: back up the database and OpenSearch

:::danger There is no rollback
The voiceprint upgrade deletes the old speaker indexes when it finishes. The only way back to
0.6.x is to restore the backups you take now, on a 0.6.x install.
:::

```bash
./opentranscribe.sh backup     # installed deployment
./opentr.sh backup             # git clone
```

Also take an **OpenSearch snapshot** of the speaker indexes (`speakers_v3`, `speakers_v4`,
`speakers_v3_backup` if present) to a repository outside the OpenSearch data volume
([snapshot API](https://docs.opensearch.org/latest/tuning-your-cluster/availability-and-recovery/snapshots/snapshot-restore/)).
See [Backup & Restore](./backup-restore.md); keep both until you are satisfied.

### Upgrade from 0.6.x with the 0.7.0 manager

**Check this if...** you upgrade a 0.6.x install with `./opentranscribe.sh`.

**Run these steps in order. Do not run your current `update-full` first.** The 0.6.x updater keeps
running its own old code after it downloads the new files, and that code cannot start 0.7.0. The
images-only `update` is not an upgrade path either: it keeps your 0.6.x compose files, and the
0.7.0 backend images never become healthy under them.

```bash
cd /path/to/opentranscribe          # the folder that holds opentranscribe.sh and .env
./opentranscribe.sh backup          # 1. back up the database
docker stop -t 120 opentranscribe-postgres && ./opentranscribe.sh stop   # 2. when idle: database first, then the old script
cp opentranscribe.sh opentranscribe.sh.0.6.bak
curl -fsSL https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/v0.7.0/opentranscribe.sh \
     -o opentranscribe.sh && chmod +x opentranscribe.sh   # 3. fetch the 0.7.0 manager
grep '^OT_IMAGE_TAG=' .env          # 4. set OT_IMAGE_TAG=v0.7.0 in .env (edit or add the line)
./opentranscribe.sh update-full     # 5. downloads 0.7.0, archives the old overlays, migrates, starts
./opentranscribe.sh download-models # 6. provision the engine's models
./opentranscribe.sh restart && ./opentranscribe.sh status
```

Your `.env`, data, volumes and certificates are not changed. `update-full` has no `--version` option: it takes its files from the release
`OT_IMAGE_TAG` names. With it unset or `latest` it takes the latest release, and stops with nothing changed if GitHub cannot be reached.
Never work around a signature refusal with `--allow-unsigned`.

`update-full` requires Docker Compose 2.24.0 or newer, verifies the release signature first (if the
verifier does not match your script's, fetch that release's `opentranscribe.sh`), and waits on
`/health/ready`. Files the release no longer ships move to `backups/layout-<UTC time>/` with a copy
of `.env`; overlays now live under `deploy/compose/` (`./opentranscribe.sh compose-files` prints the chain).

If `update-full` with the 0.6.x script already stopped with an error, your data is intact and the
0.7.0 manager is on disk: set `OT_IMAGE_TAG=v0.7.0`, run `./opentranscribe.sh update-full` again,
then step 6.

### Rolling back to 0.6.x

**There is no image rollback to 0.6.x.** `update --rollback` and `update --version v0.6.x` change only
the image tag and keep the 0.7.0 compose files, which cannot run 0.6.x:

- They define the engine service, and 0.6.x publishes no engine image. The command checks the
  images first, refuses (exit 1) and leaves the running stack alone.
- OpenSearch cannot go back: once 3.10.1 has opened `opensearch_data`, 3.4.0 cannot open it.
  `update` and `update-full` refuse any change that would start OpenSearch (or Postgres, on a
  major version) older than the one that opened its data. `--force-downgrade` does not skip this.

Going back means a **fresh 0.6.x install restored from the backups** you took ([Restore](./restore.md)).
Within 0.7.x, `--rollback` refuses (exit 1) when the target image lacks the live schema revision;
restore your backup instead (`./opentranscribe.sh restore <backup>` leaves services stopped).

### Provision the engine's models

The engine does not download models on first use. Fetch and verify them once, after the update:

```bash
./opentranscribe.sh download-models        # installed deployment; then restart
./opentr.sh start prod --build             # source checkout: builds all images
./scripts/ops/download-models.sh           # source checkout: provisions the models
./opentr.sh engine healthcheck --ready     # source checkout; installed: ./opentranscribe.sh status
```

On a GPU host this also fetches the [NVIDIA streaming models](../features/local-transcription-models.md#the-streaming-models-are-installed-by-default)
(4.8 GB more to download, 9.9 GB on disk, their licences accepted without asking); to skip them, set `OT_ENGINE_STREAMING_MODELS=false` in `.env` first.
Every launcher creates the engine's internal secret and live-session key pair. On a GPU host the engine takes one card (`ENGINE_GPU_DEVICE_ID`);
`--gpu-scale` runs one engine per card (see [Engine](./engine-preview.md), [Multi-GPU Scaling](../configuration/multi-gpu-scaling.md)).
Air-gapped installs need a new offline package: [Offline installation](../installation/offline-installation.md).

### Hardened startup checks

**Check this if...** your `.env` predates the current installer, or you wrote it by hand.

A production install refuses to start when `FLOWER_PASSWORD` is unset or a default (`flower`,
`changeme`, a `CHANGE_ME` placeholder), or when object-store encryption is off. Encryption is **on by
default** in every install, and the object store (Silo, see [Object storage](./object-storage.md))
cannot start without `MINIO_KMS_SECRET_KEY`. Add these lines to `.env` **before** you update (your
0.6.x script does not run the check yet; the backend would refuse to start and its log names the
missing setting):

```bash
FLOWER_PASSWORD=<output of: openssl rand -hex 16>
MINIO_KMS_SECRET_KEY=opentranscribe-key:<output of: openssl rand -base64 32>
MINIO_KMS_AUTO_ENCRYPTION=on
```

Back up `MINIO_KMS_SECRET_KEY`: objects written from then on cannot be read without it. To store
objects unencrypted on purpose, set `MINIO_KMS_AUTO_ENCRYPTION=off` and
`ALLOW_UNENCRYPTED_OBJECT_STORE=true`. See [Production deployment](./production-deployment.md).

### OpenSearch moves from 3.4.0 to 3.10.1

**Check this if...** you run your own compose files, pin the OpenSearch image, or use an external cluster.

The bundled image is now `opensearchproject/opensearch:3.10.1`. It opens the existing volume in
place with no reindex, but cannot be downgraded afterwards, and the speaker and voiceprint indexes
are not rebuildable from the database: back up first. If search looks wrong, run
**Settings > Data & Storage > Search & Indexing > Reindex**. On your own cluster, 3.4.0 or newer still works.

### Search during the first start

**Check this if...** you watch the logs or the file status after the upgrade.

- **No reindex at the first start.** The existing transcript index keeps answering searches. The
  first start only adds it to a new alias, which takes one request. A later hourly maintenance step
  moves it to the new versioned layout by cloning it, without re-embedding anything. Searches keep
  answering during the move; index writes pause for the seconds the clone takes and are retried.
- **Files indexed while the engine loads wait for it.** The engine embeds search text, and it loads
  its models after it starts. Until it answers, a file that finishes transcription shows search
  indexing as waiting for search embeddings. Once the engine is ready the file is indexed with
  vectors, usually within ten minutes; it is never indexed keyword-only. If the engine has not
  answered about ten minutes after the start, the backend log says so, and the check repeats
  every ten minutes.

## Changes that come with the engine

- **Remote LLM providers receive masked text by default**, even with content redaction off (system
  setting **Mask personal information before remote LLM providers**; a super admin can switch it off).
  A local model is unaffected. See
  [Bring your own model](../features/bring-your-own-model.md#the-masking-floor-for-cloud-providers).
- **A saved API key can no longer be read back** (the key field is write-only, **Replace key**);
  admin media-source responses return `has_password`. A script that read keys must keep its own copy.
- **No hybrid mode, no Python CPU Whisper**; the per-file **Fast** choice (`base`) is not offered
  ([Hardware requirements](../installation/hardware-requirements.md)).
- **One file model:** an install that never chose an ASR engine runs **Whisper**, at the size chosen,
  for every file; **Auto** (English to Parakeet, filler words dropped) is now opt-in. A chosen model that is
  not downloaded fails its files; `download-models` fetches the one `WHISPER_MODEL` names. See [Which model stays loaded](../features/whisper-models.md#which-model-stays-loaded).
- **Whisper runs at FP16** (0.6.x chose `int8_float16`); INT8 is opt-in: [Model precision](../features/model-precision.md).
- **Audit events** are written to a database outbox first and delivered by `celery-beat` and the
  utility worker, so keep both running. Load the `AuditSpoolDegraded` alert from
  `deploy/monitoring/prometheus/rules/opentranscribe.yml` and alert on `audit_outbox_stuck_events > 0`
  ([Audit record integrity](./audit-outbox.md#governance-audit-outbox)).
  `AUDIT_LOG_ASYNC_INDEXING=false` goes back to indexing on the request.

### Local models the engine does not run

The engine runs every faster-whisper 1.2.1 model name (including `.en`, `large-v3-turbo` and the
distil builds), **CrisperWhisper** (non-commercial; accept its licence before download) and
**Parakeet TDT 0.6B v3 and v2**. A saved choice of any of them is kept. For a name outside that
catalog, the `v496` migration replaces the deployment default (`asr.local_model`), user local ASR
configurations and the model requested for unfinished files with `large-v3-turbo`. A `WHISPER_MODEL`
in `.env` is read as `large-v3-turbo`; remove it or set a served model. See
[Local transcription models](../features/local-transcription-models.md).

## Other upgrade pages

[Voiceprint upgrade](./voiceprint-upgrade.md), [sign-in, network and stored secrets](./upgrading-to-0-7-0-sign-in.md),
[compose files and busy servers](./upgrading-to-0-7-0-compose.md),
[removed settings and flags](./upgrading-to-0-7-0-removed-settings.md) and
[API, erasure and legal-hold changes](./upgrading-to-0-7-0-api.md).

## Migrations in this release

All run in the `migrate` step, from `v457` (0.6.1) to the newest revision in
[`backend/alembic/versions/`](https://github.com/davidamacey/OpenTranscribe/tree/master/backend/alembic/versions).
Two of them scan whole chat tables: `v474` records which recordings each stored answer cited, and
`v524` lower-cases the recording ids stored in chat scopes. On a database with a long chat history
the step takes longer; plan for it. Downgrading past `v479` is not supported once the voiceprint upgrade
has finished; restore your backups instead.
