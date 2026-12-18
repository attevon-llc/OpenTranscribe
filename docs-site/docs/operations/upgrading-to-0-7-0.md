---
title: Upgrading to 0.7.0
description: Upgrading an existing 0.6.x install to 0.7.0, the release that brings the Rust engine, live transcription, on-demand playback and bring-your-own-model. What to do first, the removed settings, the one-way voiceprint upgrade and the changes that need your attention.
---

0.7.0 is a large release: the speech and media work moves from Python into a Rust service, the
**engine** (`ot-engine`), and it ships live transcription, on-demand video playback, per-task
language-model connections and transcript import. Upgrading from 0.6.x is still the usual
routine (back up, update, and the `migrate` step brings the database up to date before the
backend starts), with these things to know before you start:

1. **The voiceprint upgrade is one-way.** There is no downgrade to 0.6.x except a restore of the
   backups you take now. See [Voiceprint upgrade](./voiceprint-upgrade.md#voiceprint-upgrade).
2. **Upgrade with the 0.7.0 manager, not your 0.6.x script.** The 0.6.x compose files do not work
   with the 0.7.0 images. See [below](#upgrade-from-06x-with-the-070-manager).
3. **The engine needs its models provisioned.** A new `ot-engine` service replaces the Python
   Whisper, PyAnnote and PyAV paths. It is not ready, and every file stays in processing, until
   its models are downloaded and verified (several GB, ungated, no Hugging Face token). See
   [Provision the engine's models](#provision-the-engines-models).
4. **Some settings are gone.** An old `.env` still loads, but the variables in
   [Removed settings](#removed-settings-and-flags) do nothing, and a few behaviours differ; see
   [Changes that come with the engine](#changes-that-come-with-the-engine).
5. **The NVIDIA driver must be 570 or newer** for a GPU install (the engine uses the driver's CUDA
   and the hardware video encoder).
6. **The database migrates from revision v457 to v497** in one `migrate` step. See
   [Migrations in this release](#migrations-in-this-release).

The rest of this page lists the changes that can stop an existing install from working until you
adjust a setting, so that nothing surprises you. They are marked **Check this if...**. The full
list of changes is in the [changelog](https://github.com/davidamacey/OpenTranscribe/blob/master/CHANGELOG.md).

## Do this first

### Before you upgrade: back up the database and OpenSearch

:::danger There is no rollback
The voiceprint upgrade deletes the old speaker indexes when it finishes. OpenTranscribe 0.7.0
offers **no downgrade path** to 0.6.x. The only way back is to restore the backups you take
now, on a 0.6.x install.
:::

Take both backups before you upgrade:

```bash
# 1. The database (an installed deployment)
./opentranscribe.sh backup

# 1. The database (a git clone of the repository)
./opentr.sh backup
```

2. An **OpenSearch snapshot** of the speaker indexes (`speakers_v3`, `speakers_v4`, and
   `speakers_v3_backup` if you have it), taken with OpenSearch's
   [snapshot API](https://docs.opensearch.org/latest/tuning-your-cluster/availability-and-recovery/snapshots/snapshot-restore/)
   to a repository outside the OpenSearch data volume.

See [Backup & Restore](./backup-restore.md). Keep both until you are satisfied with the
upgraded install.

### Upgrade from 0.6.x with the 0.7.0 manager

**Check this if...** you upgrade a 0.6.x install with `./opentranscribe.sh`.

**Run these steps in order. Do not run your current `update-full` first.** The 0.6.x updater keeps
running its own old code after it downloads the new files, and that code cannot start 0.7.0. The
0.7.0 manager moves the compose overlays to `deploy/compose/` and creates the engine's secret, so
get it first. The images-only `update` (with or without `--version`) is not an upgrade path
either: it keeps your 0.6.x compose files, and the 0.7.0 backend images (no `curl`, a Python
health probe) never become healthy under them.

```bash
cd /path/to/opentranscribe          # the folder that holds opentranscribe.sh and .env
./opentranscribe.sh backup          # 1. back up the database
./opentranscribe.sh stop            # 2. stop with the old script
cp opentranscribe.sh opentranscribe.sh.0.6.bak
curl -fsSL https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/v0.7.0/opentranscribe.sh \
     -o opentranscribe.sh && chmod +x opentranscribe.sh   # 3. fetch the 0.7.0 manager
grep '^OT_IMAGE_TAG=' .env          # 4. set OT_IMAGE_TAG=v0.7.0 in .env (edit or add the line)
./opentranscribe.sh update-full     # 5. downloads 0.7.0, archives the old overlays, migrates, starts
./opentranscribe.sh download-models # 6. provision the engine's models
./opentranscribe.sh restart && ./opentranscribe.sh status
```

Your `.env`, data, volumes and certificates are not changed by the upgrade (step 4 is your own
edit). `update-full` has no `--version` option: it takes its files from the release that
`OT_IMAGE_TAG` in `.env` names.

:::tip Pin the release (step 4)
`OT_IMAGE_TAG=v0.7.0` makes `update-full` take exactly this release. With it unset or `latest`,
`update-full` takes the latest published release instead: it says so, and stops with nothing
changed if GitHub cannot be reached to name that release. Do not work around a signature refusal
with `--allow-unsigned`.
:::

What `update-full` checks and does:

- **Docker Compose 2.24.0 or newer is required.** If yours is older, it stops before it changes
  anything; update Compose and run it again.
- **It verifies the release signature first.** The manager uses its own built-in keyring and loads
  the release's verifier (`scripts/lib/release-verify.sh`) only if that file's pinned SHA-256
  matches, fetching the release's copy when the local one is missing or different. If the
  release's verifier does not match the one your script shipped with, it refuses and tells you to
  fetch that release's `opentranscribe.sh`; do so and run `update-full` again. Instead of steps 3
  to 5 you can re-run the installer command in the same folder; it checks every file against the
  release's signed file list before it writes one.
- **Files the release no longer ships move to `backups/layout-<UTC time>/`**, together with a copy
  of `.env`. That includes the old overlays in the install root and the scripts that moved into
  subfolders of `scripts/`. If you start compose by hand with `-f docker-compose.<name>.yml`, those
  files are now under `deploy/compose/`; `./opentranscribe.sh compose-files` prints the chain.
- **It waits on `/health/ready`**, not `/health`, so it reports success only when the schema is at
  its head and the services are ready.

**If you already ran `update-full` with the 0.6.x script** and it stopped with an error, your data
is intact and the 0.7.0 manager is on disk: set `OT_IMAGE_TAG=v0.7.0` and run
`./opentranscribe.sh update-full` once more, then step 6.

### Rolling back to 0.6.x

**There is no image rollback to 0.6.x.** `update --rollback` and `update --version v0.6.x` change
only the image tag and keep the 0.7.0 compose files, and those files cannot run 0.6.x:

- They define the engine service (`ot-engine`), and 0.6.x publishes no engine image. Before it
  stops anything, the command checks that every image the compose files name is available. It
  refuses (exit 1), names the missing `opentranscribe-engine:v0.6.x` image, and leaves the running
  stack alone.
- OpenSearch cannot go back either. 0.7.0 runs OpenSearch 3.10.1, and once 3.10.1 has opened the
  `opensearch_data` volume, 3.4.0 cannot open it (see [below](#opensearch-moves-from-340-to-3101)).
  `update` and `update-full` refuse, before stopping anything, any change that would start
  OpenSearch on an older version (or Postgres on an older major version) than the one that opened
  its data. `--force-downgrade` does not skip this check: it guards against data loss.

Going back to 0.6.x means a **fresh 0.6.x install restored from the backups** you took before the
upgrade: the database backup and the OpenSearch snapshot (see
[Backup & Restore](./backup-restore.md)). The danger box at the top of this page applies.

`--rollback` still makes its other checks within 0.7.x. It reads the live schema revision from
Postgres and asks the target image whether its migrations contain that revision. If they do not,
it refuses (exit 1) and tells you to restore the backup you took before upgrading
(`./opentranscribe.sh restore <backup>` leaves the services stopped so you can choose the image)
and run it again. It skips that check, with a warning, when Postgres is not running, and
`--force-downgrade` skips it too. `--force-downgrade` never skips the missing-image or
data-service refusals.

### Provision the engine's models

The engine does not download models on first use. Fetch and verify them once, after the update:

```bash
# Installed deployment
./opentranscribe.sh update-full            # pulls the new images, including opentranscribe-engine
./opentranscribe.sh download-models        # provisions and verifies the engine's models; required
./opentranscribe.sh restart

# Source checkout
./opentr.sh start prod --build             # builds backend, frontend, docs and engine images
./scripts/ops/download-models.sh
```

Every launcher creates the engine's internal secret (`./secrets/ot_engine_internal_secret`) and the
live-session token key pair before it starts the stack, so there is nothing to create by hand. On a
GPU host the engine takes one card (`ENGINE_GPU_DEVICE_ID`, default `GPU_DEVICE_ID`); see
[Engine](./engine-preview.md). `--gpu-scale` now runs one engine per card in
`ENGINE_GPU_DEVICE_IDS` (unset: `ENGINE_GPU_DEVICE_ID`, then `GPU_SCALE_DEVICE_ID`) instead of more
workers on one card; see [Multi-GPU Scaling](../configuration/multi-gpu-scaling.md). Then check that it is ready:

```bash
./opentr.sh engine healthcheck --ready     # source checkout; on an installed deployment: ./opentranscribe.sh status
```

Air-gapped installs: build a new offline package (it now carries the engine image and
`models/engine`) and follow [Offline installation](../installation/offline-installation.md).

### Hardened startup checks

**Check this if...** your `.env` predates the current installer, or you wrote it by hand.

A production install refuses to start when `FLOWER_PASSWORD` is unset or a default
(`flower`, `changeme`, a `CHANGE_ME` placeholder), or when the bundled object store does not
encrypt objects (`MINIO_KMS_AUTO_ENCRYPTION` is set to anything but `on`). An install made by the current
installer already has both. Otherwise add these lines to `.env` **before** you run the update:

```bash
FLOWER_PASSWORD=<output of: openssl rand -hex 16>
MINIO_KMS_SECRET_KEY=opentranscribe-key:<output of: openssl rand -base64 32>
MINIO_KMS_AUTO_ENCRYPTION=on
```

From 0.7.0 on, `./opentranscribe.sh update` checks these settings and stops before changing
anything when one is missing. The script you upgrade *with* is your current one, which does not
have that check yet, so on this first upgrade add the lines yourself first; otherwise the backend
refuses to start and its log names the missing setting.

A missing or empty `FLOWER_PASSWORD` is now also refused by Docker Compose itself: the
production configuration no longer falls back to the development password `flower`, so every
`./opentranscribe.sh` command that loads it, `stop` included, ends with
`FLOWER_PASSWORD must be set in .env for production` until you add the line.

Back up `MINIO_KMS_SECRET_KEY` somewhere safe: objects written from then on are encrypted with
it, and if it is lost they cannot be read again. Objects stored before encryption was turned on
stay readable. To keep storing objects unencrypted on purpose, set
`MINIO_KMS_AUTO_ENCRYPTION=off` and `ALLOW_UNENCRYPTED_OBJECT_STORE=true` instead of the two
encryption lines. See [environment variables](../configuration/environment-variables.md).

Object-store encryption is now **on by default** in every install, development included:
`MINIO_KMS_AUTO_ENCRYPTION` counts as `on` when `.env` does not set it, and the object store
(Silo, see [Object storage](./object-storage.md)) cannot start without `MINIO_KMS_SECRET_KEY`. An
`.env` with neither line needs the key or the two opt-out lines above. From 0.7.0 on,
`./opentranscribe.sh start` (and `update` on a production install) stops with these instructions
before the object store is started. It never invents a key for an existing install, because a key
you have not backed up puts every object written with it at risk. The same checks are described
in [Production deployment](./production-deployment.md).

### OpenSearch moves from 3.4.0 to 3.10.1

**Check this if...** you run your own compose files, pin the OpenSearch image yourself, or run
an external OpenSearch cluster.

The bundled search engine is now `opensearchproject/opensearch:3.10.1` (it was `3.4.0`). This is
an in-place minor upgrade inside the 3.x line: the existing `opensearch_data` volume is opened
by the new version, and the transcript, speaker and voiceprint indices keep working without a
reindex. The image tag is in the compose files, so `./opentranscribe.sh update-full` (see
[above](#upgrade-from-06x-with-the-070-manager)) is what moves it; nothing else is needed.

- **Back up first.** OpenSearch nodes cannot be downgraded: once 3.10.1 has opened the volume,
  going back to 3.4.0 means a fresh install restored from a snapshot or from the backup below.
  The speaker and voiceprint indices are **not** rebuildable from the database, so use the
  backup that exports them (`./opentranscribe.sh backup`; see [Backup & Restore](./backup-restore.md)).
- **Reindex is a fallback, not a step.** If search results look wrong after the upgrade (for
  example, neural search answers with keyword-only results), run **Settings > Data & Storage >
  Search & Indexing > Reindex**, or `POST /api/search/reindex` as an administrator. The backend
  re-checks the embedding model and the search pipelines every time it starts.
- **Cluster settings are unchanged.** The compose file still sets the ML Commons options for CPU
  inference and model registration. 3.10 tightens the ML Commons connector address checks
  (link-local and cloud metadata addresses are always refused). The app registers no remote
  connectors, so it is unaffected; if you registered your own, read the
  [OpenSearch breaking changes](https://docs.opensearch.org/latest/breaking-changes/) page.
- **Your own cluster:** OpenSearch 3.4.0 or newer still satisfies the application, and the
  client library is unchanged (`opensearch-py` 3.x supports every 3.x server).
- **Single node only:** the shipped deployment restarts once. Do not mix 3.4 and 3.10 nodes in
  one cluster.

## What you get

- **The engine.** Whisper and Parakeet transcription, speaker detection for any number of speakers,
  voiceprints, search embeddings, reranking and personal-data detection run in one Rust service with
  one VRAM governor. See [Engine](./engine-preview.md) and [Transcription](../features/transcription.md).
- **Much smaller images.** The GPU backend and engine together are 2.14 GB, against 9.55 GB for
  the 0.6.1 backend; lite is 1.17 GB, against 2.78 GB. See
  [Image sizes](../installation/deployment-variants.md#image-sizes-and-why-the-stack-got-smaller).
- **Live transcription**, with live speaker labels and recovery from the browser's recording. See
  [Live transcription](../user-guide/live-transcription.md).
- **On-demand playback**: video a browser cannot play is converted while you watch, on the GPU's
  hardware encoder when one is free. See [Playing media](../user-guide/playing-media.md).
- **Bring your own model**: a connection for each task, more providers, discovery and a tested
  connection. See [Bring your own model](../features/bring-your-own-model.md).
- **Transcript import and JSON v2 export.** See [Transcript import](../features/transcript-import.md).
- **Service tokens**, search embedding spaces and tenant moves, search operators and facets, a
  per-file stage-timing waterfall, and word-level editing aids (forced alignment, uncertain words).

## Removed settings and flags

An existing `.env` keeps loading; these names are read by nothing now.

| Removed | Because |
|---|---|
| `TORCH_DEVICE`, `COMPUTE_TYPE`, `WHISPER_COMPUTE_TYPE`, `BATCH_SIZE`, `GPU_DEFAULT_BATCH_SIZE`, `DIARIZATION_BATCH_SIZE`, `DIARIZATION_MODEL`, `DIAR_DEVICES`, `DIAR_OVERLAP`, `SPEAKRS_ARENA_SHRINK` | The engine chooses device, precision and batching from the card it opens; see [Performance tuning](./performance-tuning.md) |
| `WHISPER_HYBRID_MODE`, WHISPER_HYBRID_CPU_MODEL | Hybrid mode is gone; a card too small for Whisper is refused with the reason, and a CPU-only host runs the engine's CPU path |
| GPU_VRAM_ADMISSION, GPU_VRAM_BUDGET_FRACTION, GPU_STAGE_VRAM_MB_ASR, GPU_STAGE_VRAM_MB_DIARIZATION, GPU_HOST_MEMORY_ADMISSION, GPU_HOST_BASELINE_MB, GPU_PER_TASK_HOST_MB, GPU_VRAM_ADMISSION_TIMEOUT_S, GPU_OOM_MAX_HALVINGS, `GPU_POISONED_MAX_REQUEUES` | The engine's governor admits work against one VRAM budget (`gpu.vram_budget_mb`, `OT_ENGINE__*`) |
| GPU_TRANSCRIBE_DEVICE_ID, GPU_DIARIZE_DEVICE_ID, `ENGINE_GPU_SPLIT`, docker-compose.gpu-split.yml, the `gpu-transcribe` and `gpu-diarize` workers and queues | One engine on one card (`ENGINE_GPU_DEVICE_ID`) does both |
| ENGINE_TRANSCRIBER_BACKEND, `ENGINE_DIARIZER_BACKEND`, `ENGINE_DIARIZER_REQUIRE_SIDECAR` and the Diarizer Backend settings | There is one speaker engine and no fallback |
| `DIAR_NATIVE_*` and the `diar-native` overlays | The sidecar is the engine now: `OT_ENGINE_URL`, `ENGINE_*`, `OT_ENGINE_*` (see [Engine](./engine-preview.md)). The `--with-engine` and `--no-engine` flags are gone: the engine is in every stack |
| `MIN_SPEAKERS`, `MAX_SPEAKERS`, `NUM_SPEAKERS` and the speaker-range inputs in the API and UI | Diarization finds any number of speakers itself; stored values are dropped by a migration |
| `PRELOAD_CPU_WHISPER` and the `cpu-transcribe` queue | CPU transcription is an engine job (`native.device = "cpu"`) |
| `NLTK_OFFLINE`, PYANNOTE_METRICS_ENABLED, `FFMPEG_THREADS`, `REDACTION_DEVICE`, `REDACTION_GPU_DEVICE_ID`, `REDACTION_MIN_FREE_VRAM_GB`, `REDACTION_PII_WORKERS`, `REDACTION_TORCH_THREADS`, `CHAT_RERANKER_TORCH_THREADS`, OT_WORKER_SHUTDOWN_BUDGET_S, `TEMP_DIR_HOST` | What they tuned no longer exists: personal-data detection, toxicity and reranking run in the engine, and media work in its sandboxed FFmpeg child |
| `DOWNLOAD_ALL_OPENSEARCH_MODELS`, OPENSEARCH_MODELS | The app no longer downloads or registers an OpenSearch neural model; search embeddings come from the engine |
| The Hugging Face token setting (`HUGGINGFACE_TOKEN` is read only by two optional overlays) | Every engine model is ungated and pinned by sha256 |

New variables you may meet: `OT_ENGINE_*`, `ENGINE_*` (the engine; see [Engine](./engine-preview.md)),
`OT_LIVE_KEY_FILE` and `OT_LIVE_PUBLIC_KEYS_DIR` (live tokens), `TRANSCRIPT_IMPORT_MAX_BYTES`,
`GROQ_*`, `GEMINI_*`, `TINFOIL_*`, `VERTEX_*`, `GOOGLE_CLOUD_PROJECT` (fallback provider settings),
and the `SEARCH_EMBEDDING_*` and `EMBEDDINGS_*` settings of the optional embedding server. Every
variable is documented in `.env.example` and [Environment variables](../configuration/environment-variables.md).

## Changes that come with the engine

- **Remote LLM providers receive masked text by default.** Text sent to a hosted provider is masked
  for personal information even when the user has content redaction off (system setting
  **Mask personal information before remote LLM providers**, on by default, in Settings, Privacy &
  Redaction, Redaction Policy). A file's first summary for a remote provider waits for its
  personal-information scan. A local model is unaffected, and a super admin can switch the floor
  off. See [Bring your own model](../features/bring-your-own-model.md#the-masking-floor-for-cloud-providers).
- **The AI personal-data detector refuses a remote model**, and the task menu offers local
  connections only. **Google Vertex AI** connections can be created, edited and tested by
  administrators only, because the identity is the server's.
- **A saved API key can no longer be read back.** The endpoint that returned a connection's key (GET on its `api-key` path) is
  removed and the key field is write-only (**Replace key**); admin media-source responses return
  `has_password` instead of the password. A script that read keys back must keep its own copy.
- **No hybrid mode, no Python CPU Whisper.** A GPU too small for Whisper is refused for
  transcription with the reason (see [Hardware requirements](../installation/hardware-requirements.md)).
  CPU-only installs are engine jobs. The per-file **Fast** choice (the `base` model) is not offered,
  because the engine does not run `base` yet; see
  [Local models the engine does not run](#local-models-the-engine-does-not-run).
- **English files route to Parakeet** under the default **Auto** engine setting, with Whisper for
  other languages; Parakeet's filler words are dropped by default (verbatim is an admin setting).
  See [Local transcription models](../features/local-transcription-models.md).
- **Stemming and sentence handling moved into the engine.** Arabic stems differ from 0.6.x
  (Snowball rather than NLTK's own port), which can change search and keyphrase results for Arabic.
- **Recordings shorter than about 10 seconds**, and a speaker heard only in a recording's last
  few seconds, get a voiceprint computed over the real audio only. In 0.6.x (as in pyannote) the
  silence that pads such a chunk skewed the voiceprint.
- **Live sessions:** if an administrator switches live off during a session, the engine keeps no
  archive and the browser's backup, recovered with **Recover**, is the only copy. A held file
  refuses recovery.
- **Playback:** the stored `.playback.m4a` renditions of 0.6.x are retired and each video gets a
  playback profile; conversion happens while watching unless an administrator chooses to convert
  ahead of time. The pinned FFmpeg is now 9.1 (the native AAC encoder defaults to a new coder; pass
  `-aac_coder fast` for the old one in your own scripts).
- **Exports:** Markdown and JSON exports include the AI summary by default (`include_summary`), and
  the JSON export is schema version 2.
- **Redaction can mask audio** (mute or tone) in what a person plays and downloads, when the user
  turns on **Mask the audio too** or an administrator mandates it.
- **Embedding migration v3 to v4** can no longer be started; the voiceprint upgrade below replaces
  it. See [Speaker voiceprint upgrade](./voiceprint-upgrade.md#voiceprint-upgrade).

### Local models the engine does not run

0.6.x ran Whisper in a Python worker. The engine runs the Whisper family on its own runtime: every
model faster-whisper 1.2.1 names (`tiny` to `large-v3` with their English-only `.en` builds,
`large-v3-turbo`, and the distil-whisper builds `distil-small.en`, `distil-medium.en`,
`distil-large-v2`, `distil-large-v3` and `distil-large-v3.5`), with `large` and `turbo` read as
`large-v3` and `large-v3-turbo`, **CrisperWhisper** (any of its names), and **Parakeet TDT 0.6B
v3 and v2**. A choice of any of them saved under 0.6.x is kept. CrisperWhisper is non-commercial
(CC-BY-NC-4.0): its licence must be accepted before the engine's copy is downloaded, and the
hosted profile does not offer it.

What happens to a name outside the catalog you saved under 0.6.x:

- **The deployment default** (`asr.local_model`, set under Local models): the `v496` migration
  replaces it with `large-v3-turbo`. The model card in **Settings, Transcription, Provider &
  Model** shows a notice naming the model you had chosen until a super admin dismisses it or
  picks another model.
- **`WHISPER_MODEL` in `.env`** naming it is not changed, but is read as `large-v3-turbo`; the
  model card says so for as long as it is set. Remove it, or set a served model.
- **A user's local ASR configuration** and **the model requested for a file that has not
  finished** (queued, processing, failed or orphaned) are replaced with `large-v3-turbo` by the
  migration, so a retry runs on the engine instead of being refused. A finished file keeps the
  model it was requested and transcribed with, as history.
- A value that is read before the migration has run (a task already queued) is treated the same
  way when it is read.

The migration writes what it changed to the system setting `asr.unserved_model_replacement`
(JSON: the replaced default, and the old value of each configuration and file by row id):

```sql
SELECT value FROM system_settings WHERE key = 'asr.unserved_model_replacement';
```

Its downgrade puts each recorded value back where the row still holds `large-v3-turbo`. The
Whisper models other than the default are installed on demand; see
[Local transcription models](../features/whisper-models.md#the-whisper-models).

Voiceprint upgrade, Voiceprint purges that were interrupted, Re-check the speaker names the 0.6.0 upgrade marked as voiceprint-made: see [The voiceprint upgrade](./voiceprint-upgrade.md).

Check this if you sign in with LDAP, PKI or a proxy, or use a load balancer: see [Upgrading to 0.7.0: sign-in, network and stored secrets](./upgrading-to-0-7-0-sign-in.md).

Check this if you run your own compose files or a busy server: see [Upgrading to 0.7.0: your own compose files and busy servers](./upgrading-to-0-7-0-compose.md).

Check this if you script against the API: see [Upgrading to 0.7.0: API, erasure and legal-hold changes](./upgrading-to-0-7-0-api.md).

## Behaviour changes that need no action

### Governance audit events are kept in the database until delivered

**Check this if...** you alert on Prometheus metrics, or you rely on the audit log as the record
of legal holds.

Placing or releasing a legal hold, editing the transcript of a held file, and changing a
collection's visibility or membership now write their audit event in the same database
transaction as the change (a new `audit_outbox` table). Before
0.7.0 these events were written after the change, and an audit log outage lost them. Now the
event waits in the database and is delivered when the audit log is back, by the existing
background scheduler (`celery-beat`) and the utility worker, so keep both running.

Two things you may notice:

- If the database cannot store the event, the change itself fails too, instead of succeeding
  without a record.
- Add an alert on `audit_outbox_stuck_events > 0` (see
  [Audit record integrity](./audit-outbox.md#governance-audit-outbox)).

All other audit events (failed sign-ins, lockouts, MFA, administrative actions) are now also
recorded in that table first and indexed into OpenSearch in the background, so a slow
OpenSearch no longer slows requests. They appear in the audit viewer a moment after the
request. `AUDIT_LOG_ASYNC_INDEXING=false` in `.env` goes back to indexing on the request.

**Action for monitoring:** load the new
`AuditSpoolDegraded` alert (it ships in `deploy/monitoring/prometheus/rules/opentranscribe.yml`). It fires
when an event could not be stored in the outbox and was indexed on the request instead, which
points at PostgreSQL or its connection pool. See [Monitoring](./monitoring.md).

### AI token limits

**Check this if...** you want to limit how much your AI features can spend, or you see "token
limit" messages after an administrator sets one.

0.7.0 adds limits on the AI tokens used by every AI feature (chat, summaries, topics, speaker
identification and AI redaction): one per user per day and one for the whole server per month,
both in UTC. They are off after the upgrade (0 means unlimited), so nothing changes until an
administrator sets them in **Settings -> AI usage**. Models running on your own server are
counted too; tick "Do not limit models that run on this server" to exempt them.

A request that would go over a limit is refused before it is sent. Chat shows a message, and a
summary, topic or speaker-identification job is marked failed with the reason. Set the daily
limit higher than one long summary, or long recordings can never be summarized.

The same page shows each user their tokens today and over the last 30 days by feature, with an
estimated cost where the model's price is known. Models on your own server show as free; a
`vllm` or `ollama` address on another company's server now shows as "not priced" rather than
free.

Administrators also see a **Spend per user** table on that page: each person's tokens today
and this month (UTC) and an estimated cost, heaviest first. A `*` marks a cost that leaves out
models with no known price. It shows counts and money only, never conversation content. The
same data is at `GET /api/admin/llm-budget/users` (administrators only).

### Transcriptions are shared fairly between users

**Check this if...** one user uploads many files at once, or you rely on strictly
first-uploaded, first-transcribed order.

Before 0.7.0 every transcription was queued at the same priority, so a user who uploaded a
folder of 500 files put every other user's file behind all 500. Now each user's first 5 queued or
running transcriptions keep the normal priority and later ones are queued one step lower, so
another user's file starts as soon as those first 5 are through. A user's own files still run in
upload order, and automatic retries always go first.

The limit is set in **Settings -> File status -> Recovery -> Fair sharing between users**
(default 5). Set it to 0 to keep the old strict first-come order. Runs already queued when you
upgrade keep their place. See
[Performance Tuning](./performance-tuning.md#fair-sharing-between-users).

### Custom vocabulary sends a file to Whisper

**Check this if...** you use a custom vocabulary with the default **Auto** engine setting.

Parakeet cannot boost words, so under **Auto** a job that has a custom vocabulary now runs on
Whisper, and the file's Processing section says why. A file you pin to Parakeet still runs there
and shows a notice that the vocabulary was not applied.

### Whisper precision is a choice you make per model

**Check this if...** you run a card short of memory.

FP16 is the default for every Whisper model on a card. 0.6.x chose CTranslate2's `int8_float16`
automatically on Turing and newer cards, so after the upgrade a GPU install serves Whisper at a
higher precision and with more GPU memory, unless you choose INT8. On **Settings > Transcription & Speakers > Model library**
you can choose INT8 for an installed model after seeing its measured trade (Large V3 Turbo: about
12 % faster and 450 MiB lighter, +0.18 points of word error rate on AMI dev; other models show
"not measured"). `./opentranscribe.sh download-models --int8 <models>` or
`OT_ENGINE_INT8_MODELS` writes the INT8 copy ahead of time; it is off by default. A change to the
model in the main slot applies at the next start. See [Model precision](../features/model-precision.md).

### The Transcription settings are split into tabs

Settings > Transcription now has Model, Model library and Provider policy (both super admin), and Cloud providers tabs.
Section links to the old Provider & Model tab open the Model tab.

### Multi-track files: choose the audio track

**Check this if...** you transcribe videos that carry more than one audio track (dubs,
commentary).

Existing files have no track list until they are next processed; they keep transcribing the first
audio track, which is what they always did. One behaviour change: speaker voiceprints and gender
estimates on a multi-track file are now computed from the same track that was transcribed (the
first, unless chosen). Before, they could be taken from a different track than the transcript.
Nothing is recomputed automatically; re-run **Re-diarize Only** on an affected file if its
speakers matter. See
[Files with more than one audio track](../user-guide/uploading-files.md#files-with-more-than-one-audio-track)
and, for the forced-language option on reprocess,
[Forcing the transcription language](../user-guide/uploading-files.md#forcing-the-transcription-language).

## Migrations in this release

All of these run by themselves in the `migrate` step, from `v457` (0.6.1) to `v497`, and none
rewrites a large table. The last column names the section that asks something of you. There is
no `v466`, `v485` or `v487` to `v489`: those numbers were never used.

| Revision | What it adds | Action |
|---|---|---|
| `v458` | A partial index for the voiceprint privacy sweeps on `speaker`, built concurrently | None |
| `v459` | `audit_outbox` for governance audit events | [Audit events](#governance-audit-events-are-kept-in-the-database-until-delivered) |
| `v460` | `llm_token_budget` counters for the AI token limits | None; limits stay off |
| `v461` | `privacy_purge_pending` for interrupted voiceprint purges | [Purges](./voiceprint-upgrade.md#voiceprint-purges-that-were-interrupted) |
| `v462` | `speaker_identity_event`, the history of speaker name changes | None |
| `v463` | Trash columns on `media_file` | [Trash](./upgrading-to-0-7-0-api.md#deleting-a-file-now-moves-it-to-the-trash) |
| `v464` | One open erasure request per subject, not per user | Cancel open erasures before a downgrade |
| `v465` | `user_hidden_media`, a per-user hide of media files | None |
| `v467` | `content_hold.authority`, so an administrator can place a platform hold | [Legal holds](./upgrading-to-0-7-0-api.md#a-legal-hold-now-freezes-the-files-content) |
| `v468` | `organization.owner_user_id` (managed editions) | None |
| `v469` | `media_file.audio_streams` and `audio_stream_index` | [Multi-track files](#multi-track-files-choose-the-audio-track) |
| `v470` | `media_file.requested_source_language` (NULL means the user's saved language) | None; a downgrade discards stored choices |
| `v471` | `owner_since` on rows an organization content transfer moves (managed editions) | None |
| `v472` | `audit_outbox.line_written` | Load the `AuditSpoolDegraded` alert |
| `v473` to `v478` | Service accounts and tokens; the sources a chat answer used; durable search-index run records; embedding spaces and tenant assignment; tenant-move runs; one persisted record per pipeline stage | None |
| `v479` | The voiceprint upgrade's run, item and review tables, and a profile's voice state. Its downgrade removes only those tables | [Voiceprint upgrade](./voiceprint-upgrade.md#voiceprint-upgrade) |
| `v480`, `v481` | Live sessions and their checkpoints; the record of who accepted which model licence | None |
| `v482` | `media_file.playback_profile`, how a browser plays each original | None |
| `v483` | Drops the stored speaker-count inputs | [Removed settings](#removed-settings-and-flags) |
| `v484` | `media_file.asr_task` (transcribe or translate), and drops the unused `translated_text` | None |
| `v486` | Drops the CPU-Whisper cold-start column and the stored Hugging Face token | [Removed settings](#removed-settings-and-flags) |
| `v490` to `v492`, `v495` | Per-task LLM assignment, connection health and provider options, per-connection usage, and the connection on/off switch | None |
| `v493`, `v494` | Which note template and text made a summary; where a file came from (`source_kind`, for imported transcripts) | None |
| `v496` | Replaces saved local-model choices the engine does not run (the default model, local ASR configurations, unfinished files' requests) with Large V3 Turbo, and records what it changed | [Local models](#local-models-the-engine-does-not-run) |
| `v497` | Copies a set `SEARCH_CHUNK_TARGET_WORDS` or `SEARCH_CHUNK_OVERLAP_WORDS` into the admin settings once | [Settings that moved](./upgrading-to-0-7-0-compose.md#settings-that-moved-into-the-admin-ui) |

Downgrading past `v479` is not supported once the voiceprint upgrade has finished; restore your
backups instead. The revisions themselves are in
[`backend/alembic/versions/`](https://github.com/davidamacey/OpenTranscribe/tree/master/backend/alembic/versions).

## Smaller changes

- The video and audio player is Video.js 10 (Plyr is gone); the frontend builds on SvelteKit 3.
  Custom CSS that targeted `.plyr` selectors no longer applies.
- The thumbnail of an imported video is a representative frame, not a black opening frame.
- Base images moved to PostgreSQL 17.12, Redis 8.2.11 and nginx 1.31.10 (minor updates inside
  the same major versions). Backend and frontend dependencies were refreshed. Builds install npm
  packages with `--ignore-scripts`.
- The sign-in speed target in the load test is 800 ms at the 95th percentile.
- LDAP: a username containing braces no longer breaks sign-in, and a failed nested-group lookup no
  longer deactivates a user during directory sync.
- Non-English interface languages are labelled machine-translated in Settings > Profile & Security.
- **Managed editions:** deleting an account now hands the person's organization content to an
  administrator first. Code that creates organizations must call
  `services.organization_owner.set_owner`, or organization erasure answers 409
  `org_owner_required`.

## For developers and extension authors

`./opentr.sh` (the checkout script) is stricter. It exits with the status of the command it ran
(it used to end in `exit 0`, so `healthcheck-all` always looked healthy), an unknown flag to `start`
or `reset` is an error, `rebuild-frontend` and `rebuild-backend` refuse options they do not
implement, and a declined `reset`, `remove` or `purge` exits `1`. `start` and `reset` warn when a
GPU device id you exported in your shell is replaced by `.env` or a flag. `--dry-run` writes
nothing and does not build or pull images.

**Check this if...** you run your own Python package on top of the backend image (extra routers,
a capability resolver, custom sign-in, a protected-media plugin) and it imports from `app.*`.

`CLOUD_SEAM_VERSION` (`backend/app/auth/constants.py`) is `14` (it was `13`). Several large modules
were split by concern and no compatibility aliases were kept, so an extension that imports a moved
name fails when it is imported, not when a request arrives.

| Old import | New import |
|---|---|
| `app.core.constants.CeleryQueues` | `app.core.queues.CeleryQueues` |
| `app.services.jobs.task_detection_service.RECOVERED_AFTER_STUCK` | `app.core.task_config.RECOVERED_AFTER_STUCK` |
| `app.core.constants.DEFAULT_CHAT_*` | `app.core.chat_defaults.DEFAULT_CHAT_*` |
| `app.auth.audit.query_audit_logs` | `app.auth.audit_query.query_audit_logs` |
| `app.core.capabilities.require_capability` | `app.api.capability_dependency.require_capability` |
| `app.core.security.create_access_token` | `app.auth.direct_auth.create_access_token` (signature changed) |

The second access-token issuer was removed. Call
`app.auth.direct_auth.create_access_token(data, expires_delta)` and put your own claims in
`data` beside `sub`. The issuer always sets `exp`, `iat`, `jti` and `type` itself and ignores
your values for them, and tokens no longer carry an `alg_version` claim. Code that read the
client address from `app.api.endpoints.auth.lifecycle_gates._get_client_info` should call
`app.utils.client_ip.resolve_client_ip(request)` instead.

Protected-media plugins (modules in `app.services.media_sources.protected_media_plugins`) now implement a
contract in which a fetch is one value, `MediaRequest(url, user_id, credentials)`: `can_handle`,
`extract_info` and `download` take it instead of separate `url`, `credentials` and `user_id`
arguments (`app/services/media_sources/protected_media_protocol.py`). The registry discovers plugins on first
use and no longer depends on import order. Tag services take a required
`TagScope(user_id, organization_id)` instead of loose `user_id` and `organization_id` arguments, so
a caller that omits the scope fails at once instead of working in the wrong tenant.

After updating the imports, run `python -c "import <your_extension>"` in the new backend image
before you deploy. The names an extension may rely on are listed in
`backend/tests/fixtures/extension_surface.txt`; a test fails when one of them moves.
