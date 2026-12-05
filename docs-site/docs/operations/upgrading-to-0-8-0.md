---
title: Upgrading to 0.8.0
description: What to expect when you upgrade an existing OpenTranscribe install to 0.8.0, including the one-way voiceprint upgrade and the backup you must take first.
---

# Upgrading to 0.8.0

Back up, update, and the `migrate` step brings the database up to date before the backend
starts. This release also upgrades every stored **voiceprint** (the voice fingerprint behind
speaker suggestions) to a new speaker model. That upgrade runs in the background after the first
start, and it is **one-way**: read [Voiceprint upgrade](#voiceprint-upgrade) before you upgrade.
The full list of changes is in the
[changelog](https://github.com/davidamacey/OpenTranscribe/blob/master/CHANGELOG.md).

## Do this first

### Before you upgrade: back up the database and OpenSearch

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

The migration that creates the voiceprint upgrade's tables (the run, its items and the review
queue) is applied by the `migrate` step before the backend starts. Its downgrade removes only
those tables.
