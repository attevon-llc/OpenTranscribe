---
title: Privacy profile lifecycle and retention sweeps
description: Profile lifecycle states, the privacy retention sweep, the profile access log and the voiceprint retention sweep.
---

Part of [Privacy purge and retention](./privacy-purge-and-retention.md).

## Profile lifecycle

`services/privacy/profile_lifecycle.py` holds three actions on a speaker profile. Who may call them:
the profile's owner, an administrator of its organization, or the platform role where it reaches; anyone
else gets a 404, the same as for a missing profile. None is available under a support-access grant.

- **Withdraw consent.** One transaction sets `consent_state` to `withdrawn` and appends a `withdraw`
  record (method `subject_self` when the owner asks, `admin_recorded` otherwise), then a `profile`
  purge is queued with reason `withdrawal`. The state is saved before the purge is queued, so when the
  broker is down the route answers 503 with consent already withdrawn, and a repeat call queues the
  purge again without writing a second record. Open live sessions are told the matchable set changed.
- **Restrict** (Art. 18). Sets or clears `restricted_at`. Nothing is deleted: the profile is kept but
  no longer matched or updated. A repeat keeps the original time.
- **Delete.** The avatar objects are deleted first, every version, and verified: if one cannot be
  deleted the route answers 503 and nothing has changed. Then the row-level work the route always did
  (speakers unlinked, the profile's name taken back from what it labelled, clusters rebuilt, the
  profile document erased), then the purge with reason `profile_delete`, which also deletes the
  voiceprint documents of every speaker that was linked to it. The route answers 202 with the purge task
  id; the purge status is the **deletion report**. A profile that still has a speaker on a legal-hold
  file is refused with 409, as before.

## Privacy retention sweep

`privacy.retention_sweep` (utility queue, daily 05:35) runs four independent steps, each limited to
200 rows per run (the next run takes the rest). A step that fails is logged and reported as `error`;
the others still run. Every setting is off by default.

| Step | Setting | What it does |
|---|---|---|
| Profile expiry | `privacy.profile_inactivity_expiry_days` (0 = off, else 30 to 3650) and `privacy.profile_expiry_action` | A profile nobody has used for that long, and that is not named on a held file's speaker, either has its voiceprints erased (`erase_voiceprints`: a `profile` purge, the profile and its name stay, state `withdrawn`) or is deleted (`delete_profile`: every copy, as a person's delete). Both write a `withdraw` record with method `retention`. An already-emptied profile is not selected again. "Used" is `last_interaction_at` (see [Voiceprint retention sweep](#voiceprint-retention-sweep)) |
| Consent records | `privacy.consent_record_retention_days` | Deletes records past `retain_until`, which the database trigger sets when the record's file or profile is deleted. The trigger refuses every other delete |
| Export archives | `privacy.export_retention_hours` (at creation) | A `ready` archive past `expires_at` has its object deleted, every version and verified, before the row says `expired`; a job still `pending` or `running` after 6 hours becomes `failed` with `error_code` `stale` |
| Request log | `privacy.dsr_log_retention_days` | Deletes closed requests past `retain_until` |

The per-file `privacy.voiceprint_retention_sweep` is separate and unchanged: it purges the voiceprints
of old files, never a profile.

## Profile access log

Reading a speaker profile can be audited like reading a file. The event `content.speaker_profile.view`
goes through `content_audit.record_content_event`, so it is **off by default** (setting
`audit.content_access.enabled`, with the `audit.content_access` capability), deduplicated per actor,
profile and surface for 15 minutes, stamped with the organization and owner of the profile, and never
carries a name. The profile list records one event with the exact count and at most 100 profile
uuids; the occurrences route records the profile it read. Deleting a profile
(`speaker_profile.delete`) is a governance event: always recorded, in the change's own transaction.

## Voiceprint retention sweep

An operator can have voiceprints destroyed once nobody has used them for a set time. It is off by
default: the system setting `privacy.voiceprint_retention_months` is `0`. A value such as `24`
turns on a daily task (`privacy.voiceprint_retention_sweep`, 05:25).

A voiceprint is **used** when a person links or unlinks a speaker to a profile, edits the profile,
accepts or rejects a suggestion for it, or when an automatic voiceprint match writes a link. Viewing
a profile, computing a suggestion and maintenance (re-embedding, cluster rebuilds, migrations,
purges) do not count. The time is `speaker_profile.last_interaction_at`. Because automatic matches
count, a voice that keeps being recognised stays in use.

A file is due when it was uploaded before the cutoff, **every** profile linked to one of its
speakers was last used before the cutoff (an unlinked speaker counts as due), nobody holds the file
(legal or organization hold), and it still has voiceprints. Due files go to the file-scoped
voiceprint purge (at most 200 per day). That purge removes the files' speaker voiceprints and
recomputes each affected profile from its remaining speakers; it never deletes a profile. A stale
profile left with no speakers is **listed** in the task result for review, not deleted: deleting a
named person record is a human decision.

The file-scoped purge is part of this build. The sweep returns `unavailable` (and logs that nothing
was destroyed) only if the purge it finds has no `files` scope.
