---
title: "The voiceprint upgrade"
description: "The voiceprint upgrade"
---

![/settings > Voiceprint upgrade: Running, per-phase progress, pause](/img/screenshots/settings/admin-voiceprint-upgrade.png)

Part of [Upgrading to 0.7.0](./upgrading-to-0-7-0.md).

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
