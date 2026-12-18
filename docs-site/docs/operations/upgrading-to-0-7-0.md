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
   backups you take now. See [Voiceprint upgrade](#voiceprint-upgrade).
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
  it. See [Speaker voiceprint upgrade](../configuration/embedding-migration.md).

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
[Local transcription models](../features/local-transcription-models.md#the-whisper-models).

## Voiceprint upgrade

### What happens

0.7.0 computes every voiceprint with the pyannote community-1 speaker model, run by the
`ot-engine` service. Voiceprints from earlier releases (the 512-dimension v3 and the
256-dimension v4 spaces) cannot be compared with the new ones, so they are re-computed:

1. On the first start, the backend creates the new speaker index, `speakers_v5`, points the
   `speakers` alias at it, and, if an old speaker index exists, starts the **voiceprint upgrade**
   automatically. A new install has nothing to upgrade and starts nothing.
2. The upgrade re-computes each speaker's voiceprint from your stored media and the speaker
   segments you already have. It never re-transcribes a file and never changes a transcript.
3. Files whose speakers are linked to a voice profile by a person go first, then speakers named
   by a voice match, then everything else; newest files first within each group.
4. Profiles and voice clusters are rebuilt from the new voiceprints, and speakers are matched
   again so that the names you gave stay attached.
5. When everything is upgraded and checked, the old speaker indexes are deleted and the run is
   **complete**.

The upgrade keeps going across restarts: it picks up where it stopped.

The same upgrade runs again whenever a later engine computes voiceprints differently. An install
that already holds `speakers_v5` voiceprints from a pre-release engine build, made before the
short-recording fix above, copies them to `speakers_v5_retired`, empties `speakers_v5`, and
re-computes them the same way; the copy is deleted when the run completes.

### What works meanwhile

- **Works normally:** upload, transcription, speaker detection, transcripts, editing, search,
  chat, summaries, playback, exports, and the speaker names already shown.
- **New uploads** get new-model voiceprints straight away. They are matched only against voice
  profiles that are already upgraded, which is why profiles go first.
- **Paused until a profile is upgraded:** automatic voice-match suggestions against that profile.
- **Paused until the upgrade completes:** *Re-cluster all* (it answers that the upgrade is
  running) and the automatic voiceprint consistency repair. Profile sync, the orphan sweep and
  voiceprint retention keep running.
- A banner tells every user the upgrade is running and how far it has got, and links to their
  review queue when they have something to review.

### Progress, pause and throttle

Administrators follow the upgrade on its admin page, **Voiceprint upgrade**: the state, progress per
phase, the rate and an estimate of the time left, counts by skip reason, a CSV of skipped and
review items, and the engine's model fingerprint. From there you can pause, resume or stop the
run and set its **throttle**.

The throttle is the share of time the upgrade may keep the engine busy (5 to 100 percent; 25 by
default). The engine also admits upgrade work only within its background share, so a person
waiting on a transcription is served first. For a large library, set the throttle to 100
overnight and back to 25 in working hours.

### How long it takes

The time depends on the hours of audio with speakers, the GPU and the throttle. Measured figures
for the rehearsal corpus are published with the release once the rehearsal (gate GE) has run.
At the default throttle, plan for the upgrade to run in the background for hours on a large
library; the install is usable the whole time.

### The review queue

Nothing is ever relabelled silently. When the new voiceprint disagrees with a name, the match is
weak, the voice is unclear, or the media file is missing, the speaker goes to the **review queue**
instead. Each user sees their own items (organization administrators also see their
organization's), with **Keep current**, **Accept candidate** and **Unlink**. Every decision is
recorded in the speaker's identity history.

### Profiles that need a new sample

A voice profile whose speakers could not be upgraded (for example, every one of its recordings
was deleted or has too little speech) keeps its name and links but has no voiceprint. It is
marked **needs sample**: link it to a speaker in a newer recording, and its voiceprint is built
again from that.

### What the upgrade never does

- It never re-creates a voiceprint that was erased, or one whose file or organization has
  voiceprints switched off or consent declined.
- It never deletes the only copy of a voiceprint kept by a legal hold: while a held recording's
  voice has no new copy, the run pauses with the reason `held_voiceprints_unmigrated` and keeps
  the old indexes. Releasing the hold lets it finish.
- It never mixes two speaker models in one index: if the engine reports a different model than
  the index holds, the run pauses with `engine_model_changed` and writes nothing.

## Check this if you sign in with LDAP, PKI or a proxy, or use a load balancer

### LDAP certificate verification

**Check this if...** you sign in through LDAP over `ldaps://` or StartTLS.

The directory's TLS certificate is now verified by default. A directory that presents a
private or self-signed certificate stops accepting sign-ins after the upgrade until you tell
OpenTranscribe how to trust it, in Settings, Authentication or in `.env`:

| Setting | `.env` variable | Use it when |
|---|---|---|
| `ldap_ca_cert_file` | `LDAP_CA_CERT_FILE` | The certificate comes from a private CA. Point it at the CA bundle (PEM). |
| `ldap_tls_server_name` | `LDAP_TLS_SERVER_NAME` | You connect by IP address or an alias, but the certificate lists a different name. |
| `ldap_tls_skip_verify` | `LDAP_TLS_SKIP_VERIFY` | Last resort: turns verification off and logs a warning on every connection. |

A value set in the Settings panel wins over the `.env` variable. A setting left empty in the
panel keeps the `.env` value, and saving other LDAP fields no longer clears it.

LDAP referrals are no longer followed. See [LDAP authentication](../authentication/ldap.md)
for the full setting list.

### PKI and trusted-header sign-in

**Check this if...** you use PKI / mTLS sign-in, or header-based sign-in behind your own
authenticating proxy (`PROXY_ENABLED`), and the proxy does not run as a container on the same
Docker network as the backend.

The backend no longer accepts identity headers from its own default gateway, even when
`PKI_TRUSTED_PROXIES` or `PROXY_TRUSTED_PROXIES` covers that address. On Docker the gateway is the
host itself and every client the Docker userland proxy relays to a published port, so a header
sent to the backend port from the host could sign in as any user, an administrator included. After
the upgrade:

- **PKI:** the proxy that verifies client certificates must be a container on the backend's
  network, as the shipped `--with-pki` setup is. PKI has no shared secret, so a PKI proxy on the
  host is refused.
- **Trusted-header sign-in:** a proxy on the host that reaches the published backend port keeps
  working only when `PROXY_SHARED_SECRET` is set; the proxy sends it in
  `X-OpenTranscribe-Proxy-Secret` (see [Proxy authentication](../authentication/proxy.md)).
  Without a secret it is refused.

A refused request is logged by the backend with the words `this container's default gateway`;
sign-in then fails or falls through to the other methods until you fix the proxy.

### MediaCMS sources and plain HTTP

**Check this if...** you import from a MediaCMS server that is served over plain `http://`.

A media source now records its scheme, and sign-in credentials are only ever sent to the
scheme, host and port you configured. An address without a scheme means `https`. A source that
was saved without a scheme and is really served over plain HTTP stops signing in after the
upgrade: edit it in Settings, Media Sources and enter the address as `http://host[:port]`. The
form warns while you type an `http://` address, and the saved source shows an
"Unencrypted (http)" badge.

If two older sources point at the same server, the address of either can only be changed after
one of them is deleted. Their other fields stay editable.

### Which network addresses the ports listen on

**Check this if...** another machine reaches OpenTranscribe through port 5174 (the API),
5183 (the docs) or 5173 (the web UI) instead of the HTTPS address.

In production, the API and docs ports now listen on the server itself (`127.0.0.1`). Browsers
are not affected: they reach both through the web UI's `/api` and `/docs/` paths. When the
HTTPS proxy is set up (`NGINX_SERVER_NAME`), the plain web UI port 5173 also listens on the
server only, so the HTTPS address is the one way in. Without HTTPS, port 5173 keeps listening
on every interface.

| You need, from another machine | Set in `.env` |
|---|---|
| Scripts or tools calling the API port 5174 directly | `BACKEND_BIND_HOST=0.0.0.0` |
| The docs port 5183 directly | `DOCS_BIND_HOST=0.0.0.0` |
| Plain HTTP on port 5173 while HTTPS is also set up | `FRONTEND_BIND_HOST=0.0.0.0` |

Then restart with `./opentranscribe.sh restart`. Only open what you need: these ports skip the
HTTPS proxy, and over plain HTTP sign-in passwords cross the network unencrypted.

An `.env` created from an older template carries `BACKEND_BIND_HOST=0.0.0.0`, which keeps the
API port open on the network. `./opentranscribe.sh update` lists it as a stale value; change
it to `127.0.0.1` unless you need the access above.

New installs ask "Expose directly on your LAN without HTTPS?" when HTTPS is not set up. The
answer defaults to no, which keeps the web UI on the server only; answer yes, or set
`FRONTEND_BIND_HOST=0.0.0.0` later, to use plain HTTP from other devices.

### A load balancer in front of nginx

**Check this if...** a load balancer, CDN or another reverse proxy sits in front of
OpenTranscribe's own nginx, and you listed it in `RATE_LIMIT_TRUSTED_PROXIES`.

nginx now replaces `X-Forwarded-For` with the one address it saw instead of adding to what the
client sent: a client could otherwise type a new address on every request and never be rate
limited. Behind a load balancer that address is the load balancer, so every user would share one
rate-limit address. Tell nginx about the load balancer instead, in a file mounted into
`/etc/nginx/conf.d/` (example in Configuration > Environment variables, rate limits note), and
remove it from `RATE_LIMIT_TRUSTED_PROXIES`. Cloudflare in front of the public demo is already
handled by `deploy/compose/docker-compose.demo-cloudflare.yml`.

The API server now believes forwarding headers (`X-Forwarded-For`, `X-Forwarded-Proto`) only from
`RATE_LIMIT_TRUSTED_PROXIES`, where it used to believe every private network range. If you
changed Docker's address pool (`default-address-pools`) so nginx is not in `172.16.0.0/12`, set
`RATE_LIMIT_TRUSTED_PROXIES` to nginx's network in `.env`.

### Stored secrets that cannot be decrypted

If `ENCRYPTION_KEY` was rotated or a stored secret is corrupt, reading it now fails with
`SecretDecryptionError` instead of acting as if no secret was set. Provider screens list the
entry without its credential; re-enter the key. Back up `ENCRYPTION_KEY` with the rest of `.env`.

#### Stored secrets use a faster key derivation

Secrets you save from 0.7.0 on (provider API keys, MFA secrets, watch-source and backup
credentials) are stored as `v4:`, with the key derived by HKDF-SHA256. Secrets saved by 0.6.x
(`v3:`, PBKDF2-SHA256) still decrypt and need nothing from you; each one turns into `v4:` the
next time you save it. Nothing is rewritten in the background.

**If you roll back to 0.6.x**, a secret saved under 0.7.0 cannot be decrypted by the older
version: it answers as an unreadable stored secret. Re-enter that credential after the
rollback. Secrets you did not save under 0.7.0 are unaffected.

## Check this if you run your own compose files or a busy server

### Migrations run in their own step

**Check this if...** you run OpenTranscribe from your own compose files, or on Kubernetes or ECS.

The compose files now contain a one-shot `migrate` service. It applies the migrations and
exits, and only then do `backend` and the Celery workers start. The backend no longer migrates
itself in the shipped production, lite and offline files (`RUN_MIGRATIONS_ON_STARTUP=false`
there). Nothing changes for you if you upgrade with `./opentranscribe.sh update-full`, as this
page asks: it installs the new compose files, so the migration runs first, in its own step.
(`update` alone keeps your current compose files; the 0.6.x files have no `migrate` service, so
the backend migrates itself when it starts.) A failed migration is now visible in
`./opentranscribe.sh logs migrate`, and the backend is not started.

- **Own compose files without a `migrate` service:** they keep working. The backend defaults to
  `RUN_MIGRATIONS_ON_STARTUP=true` and migrates when it starts.
- **Orchestrated deploys:** run `python -m app.startup.migrate` as a Job before the rollout and
  start the API with `RUN_MIGRATIONS_ON_STARTUP=false`. If your Job ran `alembic upgrade head`,
  switch it: the new command also does the post-upgrade work `alembic` alone skips (deferred
  index builds, database role grants) and seeds the initial data.
- **A migration lock that is never released** used to make every backend wait forever. A runner
  now gives up after `MIGRATION_LOCK_TIMEOUT_S` (default 900 s), names the session that holds
  the lock, and exits with code `3`.

See [How migrations run](./upgrading.md#how-migrations-run).

### Celery worker database pools are sized per process

**Check this if...** your `.env` sets `WORKER_DB_MAX_OVERFLOW`, or you raised a worker's
concurrency (for example `CLOUD_ASR_CONCURRENCY`) or `PG_MAX_CONNECTIONS`.

A database pool belongs to one process, not one container. A prefork Celery worker (download,
cpu, cloud-asr, nlp, embedding) is a main process plus one child per `--concurrency`, and each
builds its own pool, so with the old defaults the services could open up to 285 connections
against PostgreSQL's 200. The last process to connect, the API included, then failed with
"sorry, too many clients already".

In 0.7.0:

- `WORKER_DB_MAX_OVERFLOW` now defaults to `0` (was `3`). It applies to every process of the
  prefork workers and to beat; each keeps `WORKER_DB_POOL_SIZE` (2) connections.
- The new `THREADED_WORKER_DB_MAX_OVERFLOW` (default `3`) applies to the threads-pool workers
  (the GPU workers and redaction), whose task threads share one process's pool.

The worst case with the defaults is now about 165 of the 197 connections PostgreSQL allows
ordinary roles. If your `.env` was copied from an older `.env.example`, it still says
`WORKER_DB_MAX_OVERFLOW=3`, which overrides the new default: change it to `0`, and add
`THREADED_WORKER_DB_MAX_OVERFLOW=3`. Each extra prefork child costs two connections, so raise
`PG_MAX_CONNECTIONS` with any concurrency you raise. See
[Scaling and sizing](./scaling-and-sizing.md#3-size-the-database-connection-budget).

### API capacity and overload limits

**Check this if...** your host has less than 8 GB of memory, or you saw 503 answers under load.

The API now runs `UVICORN_WORKERS` processes (default 2; each loads its own models, roughly
1 to 1.8 GB). Set `UVICORN_WORKERS=1` on a small host. An overloaded API answers 503 rather than
stalling: it waits at most 5 s for a database connection (`DB_POOL_TIMEOUT_SECONDS`), bounds each
statement to 30 s (`DB_STATEMENT_TIMEOUT_MS`), gives up on a request after 55 s of work
(`REQUEST_DEADLINE_SECONDS`, 0 turns it off), and accepts at most `UVICORN_LIMIT_CONCURRENCY`
open connections per process (512). Chat has a deployment-wide cap on replies streaming at once
(`CHAT_MAX_CONCURRENT_STREAMS_GLOBAL`, 64). See [Scaling and Sizing](./scaling-and-sizing.md).

### Chat reranking is off unless you set it

**Check this if...** your chats relied on the cross-encoder reranker.

**Rerank excerpts** now defaults to off. The default applies wherever no value was ever saved: new
installs, and upgraded installs whose administrator never changed the setting. A value saved in
Settings, Chat, Advanced features is kept as it is; nothing is rewritten. The evaluation behind the
change is in [RAG evaluation](../developer-guide/rag-evaluation.md). To turn it back on, tick **Rerank
excerpts** there.

### Settings that moved into the admin UI

Some settings moved from `.env` to the admin UI (**Settings**), so an administrator can change
them without editing a file or restarting. Nothing you configured changes on upgrade.

#### What happens to your existing `.env` value

The first time 0.7.0 starts, each variable below that is **set** in your environment is copied
into the database once, and a warning naming the variable appears in the backend log
("`<NAME>` is deprecated"). After that the stored value is the one in use and the variable is
ignored: change it in the UI, not in `.env`. A variable that is not set keeps the built-in
default. A later release stops reading these variables, so delete these lines from
`.env` at your convenience.

| Variable (deprecated) | Now set in | Default |
|---|---|---|
| `YOUTUBE_USER_RATE_LIMIT_ENABLED` | Settings > File status > Recovery > YouTube downloads | on |
| `YOUTUBE_USER_RATE_LIMIT_PER_HOUR` | same | 50 |
| `YOUTUBE_USER_RATE_LIMIT_PER_DAY` | same | 500 |
| `YOUTUBE_AUTO_RETRY_ENABLED` | same | on |
| `YOUTUBE_RECOVERY_BATCH_SIZE` | same | 3 |

Transcript chunk sizing moved too. `SEARCH_CHUNK_TARGET_WORDS` and `SEARCH_CHUNK_OVERLAP_WORDS`
are no longer environment variables. They are admin settings under Search settings: chunk size
from 50 to 1000 words (default 200) and overlap from 0 to 200 words (default 40, always below
the size). Migration `v497` copies a value you had set in `.env` into the database once, so
search behaves as before, and after that the variables are ignored. Changing either setting
offers **Save and reindex all**, because it changes the chunks of every transcript. Other search
tuning variables stay in the environment: they are measurement settings or are read only when
the index is created.

#### Variables removed because they never had any effect

These were read, then replaced by the per-user or per-deployment value on every transcription,
so setting them did nothing. They are gone from `.env.example` and the compose files; delete
them from your `.env`.

- `VAD_THRESHOLD`, `VAD_MIN_SILENCE_MS`, `VAD_MIN_SPEECH_MS`, `VAD_SPEECH_PAD_MS`: speech
  detection is set per user under Settings > Transcription, and the deployment-wide defaults
  an administrator can change in the same panel (new in 0.7.0).
- `WHISPER_HALLUCINATION_THRESHOLD`, `WHISPER_REPETITION_PENALTY`: same panel.
- `SOURCE_LANGUAGE`: the language is chosen per user and per file.
- `MODELS_DIRECTORY`: no code read it (the model cache is `MODEL_CACHE_DIR`).
- The `FLOWER_USER` and `REDACTION_CONCURRENCY` lines inside the compose `environment:` blocks.
  Both variables still work: they are read by the compose file itself (Flower's login and the
  redaction worker's concurrency).
- The `engine.gpu_split`, `engine.precompute_vad` and `engine.shared_volume_path` database keys
  were never writable from the UI and are no longer read. The split-GPU layout itself is gone:
  one engine on one card does both stages (see [Removed settings](#removed-settings-and-flags)).

#### Boolean variables now accept one set of spellings

Every on/off environment variable accepts `true`, `1`, `yes`, `on` and `false`, `0`, `no`,
`off` (any case). Before, about twenty-five of them (for example `ENABLE_OVERLAP_DETECTION`,
`USE_NATIVE_SPEAKER_EMBEDDINGS`, `PIPELINE_SCRATCH_SHARED`, `PRELOAD_GPU_MODELS`,
`ENABLE_API_DOCS`) accepted only the exact word `true` or `false`, so `1` or `no` silently did
the opposite of what was meant. An unrecognised value now logs a warning that names the variable
and uses the documented default. One keeps a deliberately strict reading:
`MEDIACMS_VERIFY_SSL` turns certificate verification off only for `false`, `0` or `no`.

#### Offline installs: documentation port

`deploy/compose/docker-compose.offline.yml` now publishes the documentation on `DOCS_PORT` with default
`5183`, like every other deployment (it was `3030`). Set `DOCS_PORT=3030` to keep the old port.

#### Media sources on a private network

A MediaCMS server on a private address (for example `http://10.0.0.5:8080`) is refused by
default, so a user cannot use the server to probe your network. A **super administrator** can
list the exact origins to allow under Settings > Media Sources > Private media hosts. The list
is empty after upgrade, and the cloud-metadata addresses stay blocked whatever it contains. The
old `MEDIACMS_ALLOWED_HOSTS` environment variable only chose which hosts count as MediaCMS
sources (a value without a scheme means `https`); it never permitted a private address and still
does not.

### Scripts you run by path have new paths

**Check this if...** a cron job, a systemd unit, a runbook or your own script calls a file under
`scripts/` by its path.

The scripts keep their names and their options; only the folder changed. The 0.7.0 manager calls
the new paths itself, and `update-full` archives the old copies in `backups/layout-<UTC time>/`.
Change the path wherever you call one directly:

| 0.6.x path | 0.7.0 path |
|---|---|
| `scripts/common.sh` <!-- move-map: keep --> | `scripts/lib/common.sh` |
| `scripts/offline-common.sh` <!-- move-map: keep --> | `scripts/lib/offline-common.sh` |
| `scripts/download-models.sh` <!-- move-map: keep --> | `scripts/ops/download-models.sh` |
| `scripts/download-models.py` <!-- move-map: keep --> | `scripts/ops/download-models.py` |
| `scripts/download-password-blocklist.sh` <!-- move-map: keep --> | `scripts/ops/download-password-blocklist.sh` |
| `scripts/fix-model-permissions.sh` <!-- move-map: keep --> | `scripts/ops/fix-model-permissions.sh` |
| `scripts/fix-shared-volume-perms.sh` <!-- move-map: keep --> | `scripts/ops/fix-shared-volume-perms.sh` |
| `scripts/generate-ssl-cert.sh` <!-- move-map: keep --> | `scripts/ops/generate-ssl-cert.sh` |
| `scripts/install-cosign.sh` <!-- move-map: keep --> | `scripts/ops/install-cosign.sh` |
| `scripts/install-offline-package.sh` <!-- move-map: keep --> | `scripts/ops/install-offline-package.sh` |
| `scripts/uninstall-offline-package.sh` <!-- move-map: keep --> | `scripts/ops/uninstall-offline-package.sh` |
| `scripts/opentr-offline.sh` <!-- move-map: keep --> | `scripts/ops/opentr-offline.sh` |
| `scripts/models-backup.py` <!-- move-map: keep --> | `scripts/ops/models-backup.py` |
| `scripts/speaker-profiles-backup.sh` <!-- move-map: keep --> | `scripts/ops/speaker-profiles-backup.sh` |
| `scripts/voiceprint-backup.py` <!-- move-map: keep --> | `scripts/ops/voiceprint-backup.py` |
| `scripts/model_download/` <!-- move-map: keep --> | `scripts/ops/model_download/` |
| `scripts/demo/` <!-- move-map: keep --> | `scripts/ops/demo/` |
| `scripts/pki/` <!-- move-map: keep --> | `scripts/ops/pki/` |

In an offline package, `install.sh`, `uninstall.sh` and `opentr-offline.sh` stay at the package
root. The installed helper is now `scripts/ops/fix-model-permissions.sh`, with
`scripts/lib/common.sh` beside it.

### Updates are signed and verified

**Check this if...** you update with `./opentranscribe.sh update-full`, install with
`setup-opentranscribe.sh`, or script either one.

Each release carries a signed list of every file the installer and `update-full` download, and
both scripts refuse any file that is missing from the list or differs from it. Releases before
0.7.0 and branch installs have no signed list: add `--allow-unsigned` for that single run. To go
back to an older signed release on purpose, add `--allow-downgrade`. Neither flag overrides an
invalid signature or a changed file. The full rules are in
[Upgrading](./upgrading.md#signed-downloads-from-v070). Restoring an older release also means
restoring a backup taken before the upgrade: the search engine and the database do not downgrade.

Published images are signed with cosign too; see [Verify our container images](./verify-images.md).

### Optional: anonymous usage report, demo mode

Both are off after the upgrade and need nothing from you. The images ship `DO_NOT_TRACK=1`; see
[Telemetry](./telemetry.md) to opt in. `DEMO_MODE=true` turns an install into a public read-only
demo (writes are refused with `403 demo_read_only`); see [Public demo](./public-demo.md). Do not set
it on an install people use.

## Check this if you script against the API

### Invitation and email-verification errors

**Check this if...** a script or client calls `POST /api/auth/invitations/lookup`,
`POST /api/auth/invitations/accept` or `POST /api/auth/verify-email`.

A bad, expired, revoked or used token still answers `400`, but `detail` is now an object,
`{"code": "...", "message": "..."}`, not a string. The codes are `invitation_invalid` (invitation
routes) and `verification_link_invalid` (verify-email); `message` is the same English sentence as
before, and every bad-token state still gets one identical answer. Read `detail.message`, or
translate from `detail.code` as the web app does. A password-policy refusal on accept is still a
plain string.

### File analytics can be null for a moment

**Check this if...** a script reads `analytics` from `GET /api/files/{uuid}` or
`GET /api/files/{uuid}/analytics` right after a speaker change.

These routes no longer compute a missing analytics row while answering. They queue the
`analytics.analyze_transcript` task (debounced per file) and answer `analytics: null` until it has
stored the row; `PUT /api/transcripts/segments/{uuid}/speaker` no longer recomputes analytics
inline either. A client should treat `null` as "not ready yet" and read again.

### Request bodies are limited

**Check this if...** an API client posts large JSON bodies.

Every route except the file-upload routes now refuses a request body over `MAX_REQUEST_BODY_BYTES`
(default 1 MiB) with `413`. Upload routes keep their own, larger ceilings. Raise the variable in
`.env` only if a legitimate client needs it.

### Adding a tag that is already on the file

**Check this if...** two clients or a bulk action can add the same tag to the same file at once.

Manual adds, bulk tag actions and auto-labelling now share one attach step. When two requests race,
the second no longer fails: it reports that the file already carries the tag.

### Speaker list API is paged

`GET /api/speakers` without `file_uuid` (an account's whole speaker list) now returns at most
1,000 speakers per call, ordered by speaker number. Pass `skip` and `limit` (up to 5,000) to read
further pages. Before 0.7.0 it returned every speaker in one response, which took minutes on
large libraries. Calls with `file_uuid`, and the `for_filter` picker, are unchanged.

### Outages now answer with an error, not an empty result

**Check this if...** a script or monitor reads status codes from the API.

0.7.0 stops reading a dependency outage as "nothing there". Each case below used to succeed or
come back empty; it now fails visibly and can be retried.

| Situation | Answer |
|---|---|
| The database has no free connection, a statement runs too long, or a request exceeds its deadline | `503` with `Retry-After` and `{"code": "server_busy"}`; at sign-in too, never `401` |
| A stored secret cannot be decrypted (`ENCRYPTION_KEY` was changed or is wrong, or the stored value is damaged) | `409` with code `stored_value_unreadable`. Re-enter the credential in its settings page. Nothing connects without credentials or overwrites the stored value |
| Revealing redacted content (transcript view, subtitles, transcript and document export) when its `transcript.view_unredacted` audit record cannot be written | `503`; the content is not shown |
| `POST /api/files/complete` when the uploaded file's header cannot be read for the content check | `503` with `Retry-After`; the upload row is kept, so retry the call. The file is not accepted unchecked |
| `GET /api/admin/timing/{task_id}` while Redis is down | `503` (was `404` "no timing data") |
| ASR local-model restart while the task broker is unreachable | `503` `worker_broker_unavailable` (was `409`) |
| `POST /embedding-migration/start` when the migration lock cannot be read | `503`; an unreadable lock counts as held, so a second migration never starts |
| An OpenSearch outage reached a speaker, voiceprint, cluster or index lookup | `503` with a fixed message (it never quotes the cluster's error text); was `500` |
| An LDAP sign-in when the directory cannot answer (unreachable, timed out, service-account bind or StartTLS refused, unusable CA file or search filter) | `503` with `Retry-After`, audited as `DIRECTORY_UNAVAILABLE`. It does not count toward lockout. A wrong password, a missing user or required group stays `401` and counts. During the outage every sign-in that did not succeed answers the same `503`, including a local account's wrong password, so the answer never reveals whether an account exists; that wrong local password still counts toward the account's lockout, and a correct one still signs in. A monitor that expected `401` during a directory outage will now see `503`. Accounts that may sign in with a local password keep that fallback |
| A sign-in through OpenID Connect whose ID token has no `sub` claim | Refused as an invalid token (the claim is now required); was an internal error |
| A Microsoft 365 email source whose token request is refused | Reported as a failed send or connection test; was an unhandled error |

Two response bodies gained fields: the three migration `stop` endpoints add
`"warnings": ["batch_task_revocation_failed"]` to a `stopped` answer when in-flight batch tasks
could not be revoked, and the embedding-migration status adds `stalled_check_failed: true` when
the stalled check could not read the database or OpenSearch. The web app retries a read answered
`503` with `Retry-After` once and shows "The server is busy" for writes; it never signs the user
out for a `503`. It also replays a read once when the request got no response at all (the
browser reports a network error when the host's network interfaces change while a request is
queued); writes are never replayed, so an upload or an edit is never sent twice.

`GET /api/admin/engine-settings/metrics` now answers `{"metrics_collected": false, "workers": {}}`
with an explanation instead of an unexplained `{}`; live worker metrics are the Prometheus
endpoints (see [Monitoring](./monitoring.md)).

### Organization erasures are scheduled, not immediate

**Check this if...** you run organizations and call `POST /api/org-admin/gdpr/erase-user/{uuid}`
or `POST /api/org-admin/gdpr/erase-organization` from a script.

Both routes used to erase at once and answer `200` with the erasure summary. In 0.7.0 they
answer `202` with a request receipt and the erasure runs 72 hours later (24 to 168, set by a
super_admin), unless an organization admin cancels it with
`POST /api/org-admin/gdpr/erasures/{ledger_uuid}/cancel`. The request now needs the admin's
password or authenticator code in the body (`{"password": "..."}` or `{"mfa_code": "..."}`) and
is refused under a support access grant. Read the result later from the erasure receipt. The
super_admin erasure routes are unchanged.

Before downgrading past this release, cancel any open organization or member erasure (migration
`v464`); the downgrade refuses otherwise.

#### Removing a member now waits before erasing their personal files

`DELETE /api/users/{uuid}` and `DELETE /api/admin/users/{uuid}` still hand an organization's
content to an administrator first. For an account that belongs to an organization they now switch
the account off and schedule the erase of its personal files `gdpr.removed_member_grace_days` later
(default 14, 0 to 21) instead of erasing at once; the answer is still `204` (admin route: `200` with
`scheduled_for`). Restore the account in that window under Settings, Privacy & Redaction, Removed
members. Set the setting to 0 to keep the old immediate erase. Accounts in no organization, which is
every community-edition account, are unchanged.

### Deleting a file now moves it to the trash

**Check this if...** you delete files through the API or a script, rely on a delete freeing
storage straight away, or use `DELETE /api/files/{uuid}/force`.

Before 0.7.0 a delete destroyed the file at once: the media in object storage, its search and
chat documents, and its database row, with no way back. From 0.7.0 every delete a person makes
moves the file to the trash instead.
The file disappears from the gallery, search, chat, exports and every other view straight away,
but nothing is destroyed until its time in the trash ends: 30 days by default. Change it in
**Settings -> Data & Storage -> File Retention** (1 to 90 days). The new length applies to files
deleted from then on; a file already in the trash keeps the date it was given. Deleted files are
listed, restored and deleted forever on the new **Trash** page, linked from the gallery toolbar
(see [Trash](../user-guide/trash.md)).

What changes for API clients and scripts:

- `DELETE /api/files/{uuid}` keeps its route and its `204` answer, but now moves the file to the
  trash. Storage is freed when the file is destroyed, not when it is deleted. A file whose
  processing is still running is no longer refused with `409 FILE_NOT_SAFE_TO_DELETE`: the
  processing is cancelled and the file goes to the trash; if it is restored it comes back as
  cancelled, and reprocessing it finishes the job.
- `DELETE /api/files/{uuid}/force` (administrators) also moves the file to the trash; it no
  longer destroys anything.
- The bulk action `delete` moves each file to the trash. Its `force` field is no longer used.
- To destroy a file now, delete it and then call `DELETE /api/files/{uuid}/purge`. It answers
  `202`, and the file is destroyed within moments by a background job. The bulk actions
  `restore` and `purge` and the routes below do the same for many files.
- New: `GET /api/files/trash` (list), `POST /api/files/{uuid}/restore`,
  `DELETE /api/files/{uuid}/purge` and `POST /api/files/trash/empty`.
- An upload you cancel while it is still uploading is destroyed at once, as before.

Who may do what: the file's owner may move it to the trash, restore it and destroy it. In an
organization, the owner and the organization's administrators may move it to the trash and
restore it, but only an organization administrator may destroy it, so a member's mistake stays
recoverable. A shared file cannot be deleted, restored or destroyed by the people it is shared
with.

Legal holds and takedowns come first. A file under a legal or organization hold cannot be moved
to the trash. A file placed under a hold while it is in the trash stays there, can still be
restored, and is never destroyed while the hold lasts; once the hold is released it is destroyed
on the next hourly check if its time is up. A file under takedown review is never destroyed from
the trash either.

What does not change:

- Retention (**Settings -> Data & Storage -> File Retention**) still deletes expired files
  permanently at the end of the retention period, without passing through the trash. It skips
  files that are already in the trash, which are destroyed when their own time ends.
- A GDPR erasure or an account deletion destroys the person's files at once, including any in
  the trash. It does not wait for the trash period.

Trashed files keep their storage until they are destroyed. The administrator dashboard's file
statistics now show how many files are in the trash and how much space they use
(`trashed_files`, `trashed_bytes`).

### A legal hold now freezes the file's content

**Check this if...** you edit files through the API or a script, or anyone edits recordings that
an administrator has placed under a legal hold (an organization hold, or the hold that comes with
a takedown).

Before 0.7.0 a legal hold blocked deleting and reprocessing a file, but its transcript, speakers,
title, tags and the rest could still be edited; a transcript edit was recorded as
`content.transcript.edit`. This deployment keeps no earlier versions of a transcript, so such an
edit overwrote the only copy of what was held. From 0.7.0 a hold preserves the file exactly as it
was: every change to a held file's content is refused with `409` and
`detail.error = "FILE_UNDER_LEGAL_HOLD"` (the same answer a delete of a held file already gave),
and each refusal is recorded as `content.hold.refused` with the action that was tried.

For what a hold means for users and administrators, see [Legal holds](../user-guide/legal-holds.md).

Routes that used to succeed on a held file and now answer `409 FILE_UNDER_LEGAL_HOLD`:

- Transcript and speakers: segment text and speaker edits (`PUT /api/files/{uuid}/transcript/segments/...`,
  `PUT /api/transcripts/segments/{uuid}/speaker`), creating, editing, merging, verifying and
  gender-confirming speakers, and assigning or deleting a speaker profile that is linked to a speaker
  on a held file.
- File details: `PUT /api/files/{uuid}` (every field).
- AI features: summarize, retry-summary, identify-speakers, extract, apply, delete suggestions and
  auto-label on a held file. `POST /api/files/batch-extract` skips held files (its answer gains
  `held_skipped`) and answers 409 only when every file asked for is held.
- Tags: adding or removing a tag on a held file, and merging, deleting, promoting or renaming with
  `confirm_merge` a tag that would remove or fold a tag on a held file. A plain tag rename still works.
- Collections: adding or removing a held file, and deleting a collection that contains one.
- Comments: editing or deleting a comment on a held file.
- Recovery: `POST /api/files/{uuid}/recover`, `POST /api/tasks/retry/{uuid}` and
  `POST /api/my-files/{uuid}/retry` answer 409 up front instead of failing later.
- The bulk action (`POST /api/files/management/bulk-action`) answers `200` as before; a held file's
  row carries `error: "FILE_UNDER_LEGAL_HOLD"`.

Operations that span many files leave a held file's speaker as it was instead of refusing (renaming
a speaker profile, confirming a profile's gender, and the speaker-cluster batch operations); their
answers gain `held_skipped`.

Background work skips a held file once its first processing run has finished: automatic summary,
topic extraction, auto-labelling, LLM speaker identification, gender detection, voice matching from
another file, a redaction rescan and the admin redaction reindex. A file held while it is still
being processed finishes that run, and its first redaction scan still runs, so a held file stays
readable where masking is required.

Still allowed on a held file: reading, searching, playing, exporting and downloading it, rebuilding
its search index and other derived copies, and adding a new comment, which is recorded as the new
`content.hold.annotation` event. `content.transcript.edit` is no longer written; earlier rows stay
in the audit log and keep their label.

An account cannot be deleted (`DELETE /api/admin/users/{uuid}`, `DELETE /api/users/{uuid}`, a SCIM
delete) while it has commented on someone else's held file: the answer is the existing
`409 FILE_UNDER_LEGAL_HOLD`, with a new `commented_files_under_legal_hold` count. A GDPR erasure of
such an account keeps those comments and the account row, and finishes once the hold is released,
as it already did for the account's own held files.

**What to do:** a script that changes a held file must have an administrator release the hold
first. Handle `409` with `FILE_UNDER_LEGAL_HOLD` as "this file is preserved", not as a transient
error to retry.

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
  [Audit record integrity](./audit-integrity.md#governance-audit-outbox)).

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

### Voiceprint purges that were interrupted

**Check this if...** you run voiceprint or gender purges (Settings -> Privacy & redaction, or
Settings -> Speaker identification for your own voiceprints), or a purge you started earlier still
shows as in progress.

A voiceprint purge deletes in two passes a minute apart. Before 0.7.0, a worker stopped between
the passes (a crash, an out-of-memory kill, a restart at the wrong moment) could leave voice-cluster
data in the search index with nothing to retry it, and a later purge of the same scope reported
success while that data was still there.

0.7.0 records the unfinished work in the database when the first pass commits. A scheduled check
every 15 minutes finishes any purge left more than an hour: it deletes and re-measures what was
left, records an audit event, and marks a purge that never reached its second pass as failed with
the reason `interrupted`. If you see that reason, run the purge again.

To run the check now, a super admin can call `POST /api/admin/privacy-policy/purge-reverify`. The
optional body `{"older_than_seconds": 3600}` sets how old a purge's record must be before it is
touched (at least 300), so a purge that is still running is not marked interrupted. It answers
202 with a task id, and each purge it handles is audited under its own purge id. Repeating it is
safe. Only one check runs at a time (a lock in Redis): a run that starts while another is going
does nothing and returns `skipped: 1`. While Redis is unreachable the check does not run and the
work waits for the next tick.

A purge interrupted before the upgrade is not in the new table, so the scheduled check cannot find
it. Remove its leftovers once after upgrading with the voiceprint orphan sweep, from a backend
container: `python -m app.scripts.sweep_orphan_voiceprints` is a dry run that only counts, and
`python -m app.scripts.sweep_orphan_voiceprints --apply` deletes every voice-cluster entry in the
search index whose cluster no longer exists in the database. If the database cannot be read, the
sweep stops without deleting anything. It skips any entry written while it runs
(`skipped_recent`).

### Re-check the speaker names the 0.6.0 upgrade marked as voiceprint-made

The 0.6.0 upgrade (migration `v449`) marked an existing speaker name as made by a voiceprint
only when the database held positive evidence (see
[Which existing speaker names count as voiceprint-made](upgrading-to-0-6-x.md#which-existing-speaker-names-count-as-voiceprint-made)).
One kind of name a person chose can still carry that mark, and a voiceprint purge clears a
marked name for good. 0.7.0 adds a command that re-checks every mark the upgrade left, against
the data as it is now. Run it from a backend container before you purge voiceprints on an install
that predates 0.6.0:

```bash
# Dry run (the default): report only
python -m app.scripts.reverify_identity_sources
# Only one organization, or one user
python -m app.scripts.reverify_identity_sources --organization-id 3
python -m app.scripts.reverify_identity_sources --user-id 42
# Return the marks whose evidence no longer holds to "unknown" (read as a person's)
python -m app.scripts.reverify_identity_sources --apply
# Return EVERY mark the upgrade made to "unknown"
python -m app.scripts.reverify_identity_sources --apply --include-evidenced
```

It prints a JSON report. In `counts`:

| Field | Meaning |
|---|---|
| `backfill_stamped` | Names that still carry the upgrade's mark. Any later rename, confirmation or match replaced the mark, so these are the names nobody has touched since |
| `evidence_holds` / `evidence_lost` | Of those, the ones whose evidence still holds today, and the ones it no longer holds for (for example, the earlier recording the match relied on was deleted). The speaker ids of each are listed |
| `shape_left_unmarked` | Unmarked names that look like an automatic match but were never proven (the upgrade left them as a person's). Reported, never marked |
| `shape_left_unmarked_with_evidence` | Of those, the ones that would pass the evidence test today. Also reported only: marking on less than proof is how a person's name gets purged |
| `summaries_to_review` | Recordings with a stored summary and a speaker name a voiceprint wrote. Their file ids are listed in `summary_file_uuids`; see below |
| `cleared` | Names returned to unknown by this run (0 for a dry run) |
| `skipped_protected` | Names on a recording under a legal hold or in quarantine. They are never changed (a hold freezes the recording as it stands); a dry run counts the ones an apply would skip |

`recorded` repeats what the upgrade itself recorded in `privacy.identity_source_backfill`, which
the command never changes.

`--apply` changes only the mark: the name, the profile link and the verified tick stay as they
are. A name returned to unknown is shown while voiceprints are off and is never cleared by a
purge, the same as any name a person typed. Each one gets an entry in the speaker's identity
history (origin `identity_reverify`), and its recording is queued for a search reindex so the name
becomes searchable again. Use `--include-evidenced` if you would rather keep every name from
before 0.6.0 than let a purge clear one that might have been a person's.

Every run, dry or not, writes a `privacy.identity_source.reverify` audit event with the scope, the
counts and the ids of the speakers it changed (never a name). An organization-scoped run is
stamped with the organization, so its administrators see it too. Exit status 3 means the names
were changed but some recordings could not be queued for a reindex (listed in
`reindex_failed_file_uuids`); while voiceprints are off their search results still hide the name
until those recordings are re-indexed (a library reindex from the admin search settings does it).

**Summaries.** A summary a language model wrote is stored as written, so it can contain a name a
voiceprint supplied. Switching voiceprints off masks that name in search and chat, not in the
stored text, and nothing rewrites it. `summary_file_uuids` lists the recordings where this can
apply. To remove the name from a stored summary, turn voiceprints off and regenerate that
recording's summary.

## Migrations in this release

All of these run by themselves in the `migrate` step, from `v457` (0.6.1) to `v497`, and none
rewrites a large table. The last column names the section that asks something of you. There is
no `v466`, `v485` or `v487` to `v489`: those numbers were never used.

| Revision | What it adds | Action |
|---|---|---|
| `v458` | A partial index for the voiceprint privacy sweeps on `speaker`, built concurrently | None |
| `v459` | `audit_outbox` for governance audit events | [Audit events](#governance-audit-events-are-kept-in-the-database-until-delivered) |
| `v460` | `llm_token_budget` counters for the AI token limits | None; limits stay off |
| `v461` | `privacy_purge_pending` for interrupted voiceprint purges | [Purges](#voiceprint-purges-that-were-interrupted) |
| `v462` | `speaker_identity_event`, the history of speaker name changes | None |
| `v463` | Trash columns on `media_file` | [Trash](#deleting-a-file-now-moves-it-to-the-trash) |
| `v464` | One open erasure request per subject, not per user | Cancel open erasures before a downgrade |
| `v465` | `user_hidden_media`, a per-user hide of media files | None |
| `v467` | `content_hold.authority`, so an administrator can place a platform hold | [Legal holds](#a-legal-hold-now-freezes-the-files-content) |
| `v468` | `organization.owner_user_id` (managed editions) | None |
| `v469` | `media_file.audio_streams` and `audio_stream_index` | [Multi-track files](#multi-track-files-choose-the-audio-track) |
| `v470` | `media_file.requested_source_language` (NULL means the user's saved language) | None; a downgrade discards stored choices |
| `v471` | `owner_since` on rows an organization content transfer moves (managed editions) | None |
| `v472` | `audit_outbox.line_written` | Load the `AuditSpoolDegraded` alert |
| `v473` to `v478` | Service accounts and tokens; the sources a chat answer used; durable search-index run records; embedding spaces and tenant assignment; tenant-move runs; one persisted record per pipeline stage | None |
| `v479` | The voiceprint upgrade's run, item and review tables, and a profile's voice state. Its downgrade removes only those tables | [Voiceprint upgrade](#voiceprint-upgrade) |
| `v480`, `v481` | Live sessions and their checkpoints; the record of who accepted which model licence | None |
| `v482` | `media_file.playback_profile`, how a browser plays each original | None |
| `v483` | Drops the stored speaker-count inputs | [Removed settings](#removed-settings-and-flags) |
| `v484` | `media_file.asr_task` (transcribe or translate), and drops the unused `translated_text` | None |
| `v486` | Drops the CPU-Whisper cold-start column and the stored Hugging Face token | [Removed settings](#removed-settings-and-flags) |
| `v490` to `v492`, `v495` | Per-task LLM assignment, connection health and provider options, per-connection usage, and the connection on/off switch | None |
| `v493`, `v494` | Which note template and text made a summary; where a file came from (`source_kind`, for imported transcripts) | None |
| `v496` | Replaces saved local-model choices the engine does not run (the default model, local ASR configurations, unfinished files' requests) with Large V3 Turbo, and records what it changed | [Local models](#local-models-the-engine-does-not-run) |
| `v497` | Copies a set `SEARCH_CHUNK_TARGET_WORDS` or `SEARCH_CHUNK_OVERLAP_WORDS` into the admin settings once | [Settings that moved](#settings-that-moved-into-the-admin-ui) |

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
