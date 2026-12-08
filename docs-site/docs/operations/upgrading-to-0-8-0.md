---
title: Upgrading to 0.8.0
description: Upgrading an existing 0.7.x install to 0.8.0, which also carries the live transcription, playback and bring-your-own-model work. What changes, what to do first, the removed settings and the one-way voiceprint upgrade.
---

# Upgrading from 0.7.x to 0.8.0

0.8.0 is a large release: the speech and media work moves from Python into a Rust service, the
**engine** (`ot-engine`), and it ships live transcription, on-demand video playback, per-task
language-model connections and transcript import. Upgrading is still the usual routine (back up,
update, and the `migrate` step brings the database up to date before the backend starts), with
five things to know before you start:

1. **The voiceprint upgrade is one-way.** There is no downgrade to 0.7.x except a restore of the
   backups you take now. See [Voiceprint upgrade](#voiceprint-upgrade).
2. **The engine needs its models provisioned.** A new `ot-engine` service replaces the Python
   Whisper, PyAnnote and PyAV paths. It is not ready, and every file stays in processing, until
   `./scripts/download-models.sh` has fetched and verified its models (several GB, ungated, no
   Hugging Face token).
3. **Some settings are gone.** An old `.env` still loads, but the variables in
   [Removed settings](#removed-settings-and-flags) do nothing, and a few behaviours differ; see
   [Behaviour changes](#behaviour-changes).
4. **The database migrates from revision v472 to v495** in one `migrate` step. See
   [Migrations in this release](#migrations-in-this-release).
5. **The NVIDIA driver must be 570 or newer** for a GPU install (the engine uses the driver's CUDA
   and the hardware video encoder).

The full list of changes is in the
[changelog](https://github.com/davidamacey/OpenTranscribe/blob/master/CHANGELOG.md).

## Do this first

### Back up the database and OpenSearch

:::danger There is no rollback
The voiceprint upgrade deletes the old speaker indexes when it finishes. OpenTranscribe 0.8.0
offers **no downgrade path** to 0.7.x. The only way back is to restore the backups you take
now, on a 0.7.x install.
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

## Upgrade

```bash
# Installed deployment
./opentranscribe.sh update                 # pulls the new images, including opentranscribe-engine
./opentranscribe.sh download-models        # provisions and verifies the engine's models; required
./opentranscribe.sh restart

# Source checkout
./opentr.sh start prod --build             # builds backend, frontend, docs and engine images
./scripts/download-models.sh
```

Every launcher creates the engine's internal secret (`./secrets/ot_engine_internal_secret`) and the
live-session token key pair before it starts the stack, so there is nothing to create by hand. On a
GPU host the engine takes one card (`ENGINE_GPU_DEVICE_ID`, default `GPU_DEVICE_ID`); see
[Engine](./engine-preview.md). Then check that it is ready:

```bash
./opentr.sh engine healthcheck --ready     # source checkout; on an installed deployment: ./opentranscribe.sh status
```

Air-gapped installs: build a new offline package (it now carries the engine image and
`models/engine`) and follow [Offline installation](../installation/offline-installation.md).

## What you get

- **The engine.** Whisper and Parakeet transcription, speaker detection for any number of speakers,
  voiceprints, search embeddings, reranking and personal-data detection run in one Rust service with
  one VRAM governor. See [Engine](./engine-preview.md) and [Transcription](../features/transcription.md).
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
| `WHISPER_HYBRID_MODE`, `WHISPER_HYBRID_CPU_MODEL` | Hybrid mode is gone; a card too small for Whisper is refused with the reason, and a CPU-only host runs the engine's CPU path |
| `GPU_VRAM_ADMISSION`, `GPU_VRAM_BUDGET_FRACTION`, `GPU_STAGE_VRAM_MB_ASR`, `GPU_STAGE_VRAM_MB_DIARIZATION`, `GPU_HOST_MEMORY_ADMISSION`, `GPU_HOST_BASELINE_MB`, `GPU_PER_TASK_HOST_MB`, `GPU_VRAM_ADMISSION_TIMEOUT_S`, `GPU_OOM_MAX_HALVINGS`, `GPU_POISONED_MAX_REQUEUES` | The engine's governor admits work against one VRAM budget (`gpu.vram_budget_mb`, `OT_ENGINE__*`) |
| `GPU_TRANSCRIBE_DEVICE_ID`, `GPU_DIARIZE_DEVICE_ID`, `ENGINE_GPU_SPLIT`, `docker-compose.gpu-split.yml`, the `gpu-transcribe` and `gpu-diarize` workers and queues | One engine on one card (`ENGINE_GPU_DEVICE_ID`) does both |
| `ENGINE_TRANSCRIBER_BACKEND`, `ENGINE_DIARIZER_BACKEND`, `ENGINE_DIARIZER_REQUIRE_SIDECAR` and the Diarizer Backend settings | There is one speaker engine and no fallback |
| `DIAR_NATIVE_*` and the `diar-native` overlays | The sidecar is the engine now: `OT_ENGINE_URL`, `ENGINE_*`, `OT_ENGINE_*` (see [Engine](./engine-preview.md)). The `--with-engine` and `--no-engine` flags are gone: the engine is in every stack |
| `MIN_SPEAKERS`, `MAX_SPEAKERS`, `NUM_SPEAKERS` and the speaker-range inputs in the API and UI | Diarization finds any number of speakers itself; stored values are dropped by a migration |
| `PRELOAD_CPU_WHISPER` and the `cpu-transcribe` queue | CPU transcription is an engine job (`native.device = "cpu"`) |
| `NLTK_OFFLINE`, `PYANNOTE_METRICS_ENABLED`, `FFMPEG_THREADS`, `REDACTION_DEVICE`, `REDACTION_GPU_DEVICE_ID`, `REDACTION_MIN_FREE_VRAM_GB`, `REDACTION_PII_WORKERS`, `REDACTION_TORCH_THREADS`, `CHAT_RERANKER_TORCH_THREADS`, `OT_WORKER_SHUTDOWN_BUDGET_S`, `TEMP_DIR_HOST` | What they tuned no longer exists: personal-data detection, toxicity and reranking run in the engine, and media work in its sandboxed FFmpeg child |
| `DOWNLOAD_ALL_OPENSEARCH_MODELS`, `OPENSEARCH_MODELS` | The app no longer downloads or registers an OpenSearch neural model; search embeddings come from the engine |
| The Hugging Face token setting (`HUGGINGFACE_TOKEN` is read only by two optional overlays) | Every engine model is ungated and pinned by sha256 |

New variables you may meet: `OT_ENGINE_*`, `ENGINE_*` (the engine; see [Engine](./engine-preview.md)),
`OT_LIVE_KEY_FILE` and `OT_LIVE_PUBLIC_KEYS_DIR` (live tokens), `TRANSCRIPT_IMPORT_MAX_BYTES`,
`GROQ_*`, `GEMINI_*`, `TINFOIL_*`, `VERTEX_*`, `GOOGLE_CLOUD_PROJECT` (fallback provider settings),
and the `SEARCH_EMBEDDING_*` and `EMBEDDINGS_*` settings of the optional embedding server. Every
variable is documented in `.env.example` and [Environment variables](../configuration/environment-variables.md).

## Behaviour changes

- **Remote LLM providers receive masked text by default.** Text sent to a hosted provider is masked
  for personal information even when the user has content redaction off (system setting
  **Mask personal information before remote LLM providers**, on by default, in Settings, Privacy &
  Redaction, Redaction Policy). A file's first summary for a remote provider waits for its
  personal-information scan. A local model is unaffected, and a super admin can switch the floor
  off. See [Bring your own model](../features/bring-your-own-model.md#the-masking-floor-for-cloud-providers).
- **The AI personal-data detector refuses a remote model**, and the task menu offers local
  connections only. **Google Vertex AI** connections can be created, edited and tested by
  administrators only, because the identity is the server's.
- **A saved API key can no longer be read back.** `GET /api/llm-settings/config/{uuid}/api-key` is
  removed and the key field is write-only (**Replace key**); admin media-source responses return
  `has_password` instead of the password. A script that read keys back must keep its own copy.
- **No hybrid mode, no Python CPU Whisper.** A GPU too small for Whisper is refused for
  transcription with the reason (see [Hardware requirements](../installation/hardware-requirements.md)).
  A per-file Fast model (tiny or base) and CPU-only installs are engine jobs; the model must be
  downloaded first (`409 local_model_not_downloaded` otherwise).
- **English files route to Parakeet** under the default **Auto** engine setting, with Whisper for
  other languages; Parakeet's filler words are dropped by default (verbatim is an admin setting).
  See [Local transcription models](../features/local-transcription-models.md).
- **Stemming and sentence handling moved into the engine.** Arabic stems differ from 0.7.0
  (Snowball rather than NLTK's own port), which can change search and keyphrase results for Arabic.
- **Recordings shorter than about 10 seconds**, or a speaker heard only in the last padded chunk,
  can get a skewed voiceprint (the same behaviour as pyannote).
- **Live sessions:** if an administrator switches live off during a session, the engine keeps no
  archive and the browser's backup, recovered with **Recover**, is the only copy. A held file
  refuses recovery.
- **Playback:** the stored `.playback.m4a` renditions of 0.7.x are retired and each video gets a
  playback profile; conversion happens while watching unless an administrator chooses to convert
  ahead of time. The pinned FFmpeg is now 9.1 (the native AAC encoder defaults to a new coder; pass
  `-aac_coder fast` for the old one in your own scripts).
- **Exports:** Markdown and JSON exports include the AI summary by default (`include_summary`), and
  the JSON export is schema version 2.
- **Redaction can mask audio** (mute or tone) in what a person plays and downloads, when the user
  turns on **Mask the audio too** or an administrator mandates it.
- **Embedding migration v3 to v4** can no longer be started; the voiceprint upgrade below replaces
  it. See [Speaker voiceprint upgrade](../configuration/embedding-migration.md).

## Voiceprint upgrade

### What happens

0.8.0 computes every voiceprint with the pyannote community-1 speaker model, run by the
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

The same upgrade runs again whenever a later engine computes voiceprints differently. The first
such change is in 0.8.0 itself: a speaker heard only in a recording's last few seconds, or in a
recording shorter than 10 seconds, used to get a distorted voiceprint, and now does not. An
install that already holds `speakers_v5` voiceprints from an earlier 0.8.0 build (a pre-release)
copies them to `speakers_v5_retired`, empties `speakers_v5`, and re-computes them the same way;
the copy is deleted when the run completes.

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

## Migrations in this release

The `migrate` step applies them before the backend starts: from `v472` (0.7.0) to `v495`. Revisions
`v485` and `v487` to `v489` are unused.

| Revision | What it adds or changes |
|---|---|
| `v473` to `v478` | Service accounts and tokens; the sources a chat answer used; durable search-index run records; embedding spaces and tenant assignment; tenant-move runs; one persisted record per pipeline stage |
| `v479` | The voiceprint upgrade's run, item and review tables, and a profile's voice state. Its downgrade removes only those tables |
| `v480`, `v481` | Live sessions and their checkpoints; the record of who accepted which model licence |
| `v482` | `media_file.playback_profile`, how a browser plays each original |
| `v483` | Drops the stored speaker-count inputs |
| `v484` | `media_file.asr_task` (transcribe or translate), and drops the unused `translated_text` |
| `v486` | Drops the CPU-Whisper cold-start column and the stored Hugging Face token |
| `v490` to `v492`, `v495` | Per-task LLM assignment, connection health and provider options, per-connection usage, and the connection on/off switch |
| `v493`, `v494` | Which note template and text made a summary; where a file came from (`source_kind`, for imported transcripts) |

Downgrading past these revisions is not supported once the voiceprint upgrade has finished; restore
your backups instead.
