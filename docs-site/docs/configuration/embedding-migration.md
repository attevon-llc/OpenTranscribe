---
title: Speaker voiceprint migration (v3 to v4)
description: Move stored speaker voiceprints from the 512-dimension v3 embedding to the 256-dimension v4 embedding, and what to do if it goes wrong
---

# Speaker voiceprint migration (v3 to v4)

This page is about the stored **speaker voiceprints**, not the semantic-search embedding model
(that one is in [Neural search setup](./neural-search-setup.md)). The UI calls the tab **Speaker
Embedding System**.

Migrating re-extracts every stored speaker voiceprint with the v4 model (WeSpeaker ResNet34-LM,
256 dimensions) in place of v3 (`pyannote/embedding`, 512 dimensions). Transcripts, speaker names
and your edits are not touched; only the voiceprints are recalculated, so speaker suggestions and
cross-file matching can differ slightly afterwards. It is a data conversion, not a speed switch.

## Who needs it

- **Anyone who will run the lite deployment.** Lite serves voiceprints only through the native
  diarization sidecar, which speaks v4. A lite install still holding v3 data cannot extract
  speaker embeddings. Migrate on a full (non-lite) deployment first, then switch to lite.
- **Anyone who wants all speaker data in the space the current diarizer produces.** New files
  already get v4 voiceprints; migrating converts the old ones so matching compares like with like.
- Nobody else has to. v3 data keeps working, and an upgrade never starts the migration.

## Check your version

1. As a super admin, open **Settings**, then **Data & Storage**, then **Speaker Embedding System**.
2. The **Mode** chip shows V3 or V4, next to the **V3 Docs** and **V4 Docs** counts.
3. On V3, an **Upgrade Available: V4 Mode** card offers **Start Migration**. On V4 the tab says
   **Using V4 Mode**.

## Before you start

- **Take a backup** (`./opentranscribe.sh backup`). Restoring one is the only way back; see
  below.
- **Transcription pauses** while the migration runs, so the GPU can re-extract embeddings. Uploads
  made meanwhile are queued and resume afterwards. Browsing and the rest of the app work normally.
- **Time** scales with the hours of audio in files that have speakers and with GPU load. The card
  shows an estimate once the migration starts. Expect hours on a library of hundreds of files and
  run it off-peak.
- Recordings where speaker recognition is turned off (by the owner's or the organization's privacy
  setting) are skipped and get no voiceprints; the tab lists how many before you start.
- Do not restart the backend, edit speaker data or delete files while it runs.

## Run it

1. Click **Start Migration**. The progress card appears and shows **Processing N of M files** with
   a progress bar and the estimate.
2. Wait until every file is processed. **Stop Migration** halts it.
3. Click **Finalize Migration**. Finalizing backfills the speaker-profile voiceprints, validates
   the counts and switches reads and writes to the v4 index. The old v3 index stays in OpenSearch
   but nothing reads it.

## If it goes wrong

- **Some files failed.** Check `./opentranscribe.sh logs backend` for the errors. Common causes are
  low disk space, out-of-memory (restart the backend) and too many GPU scale workers
  (`GPU_SCALE_WORKERS`). Click **Retry Failed Files** to process them again.
- **Skip & Mark Complete** finishes without the failed files. Those files then have no v4
  voiceprints and speaker matching may not work for them.
- **Roll back.** There is no in-app rollback. Restore a backup taken before the migration:

  ```bash
  ./opentranscribe.sh restore backups/<file>.sql --yes
  ./opentranscribe.sh restart
  ```

  A restore returns the v3 voiceprints as of the backup, and you can start the migration again
  later.

For how the index switch and the consistency repair work, see
[Speaker index aliases](../developer-guide/speaker-index-aliases.md).
