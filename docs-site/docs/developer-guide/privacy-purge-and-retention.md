---
title: "Privacy internals: purge, retention and profile lifecycle"
description: "Privacy internals: purge, retention and profile lifecycle"
---

Part of [Privacy controls internals](./privacy-controls-internals.md).

## Purge pipeline

A purge deletes what a switch only hides. It is **irreversible**.

**Targets.** Choose `voiceprints`, `inferred_gender` or both.

| Target | Deleted | Kept |
|---|---|---|
| `voiceprints` | Names and links a voiceprint made revert to unnamed and unlinked (see [Names and links a voiceprint made](./privacy-voiceprint-identity.md#names-and-links-a-voiceprint-made)), and those speakers leave promoted clusters (a promoted cluster left empty is deleted, except that a person's own purge keeps an emptied cluster another member owns and deletes only its centroid document). Speaker, profile and cluster-centroid documents in every speaker index (the legacy backup index included), selected by the speakers, profiles and clusters of the purged scope; an organization purge also deletes the documents carrying that organization's own stamp. Speaker match rows with either side in the scope. Unpromoted clusters whose members are all in the scope. Voiceprint-based name suggestions, with their confidence and detail, on any speaker, also one a person verified; that speaker's name, verified mark, profile link and identity record are left as they are (the affected speakers' status and label are refreshed and their recordings are queued for a search reindex). Each profile's embedding count and last-update time are reset. | Profiles, names a person typed or confirmed, avatars, speaker assignments a person verified, and the records of promoted clusters (their centroid documents are deleted). Another tenant's rows and documents |
| `inferred_gender` | On speakers whose gender no person confirmed: the predicted gender, the three `attribute_confidence` keys `gender`, `alignment` and `alignment_hint`, and the time the attributes were predicted | Genders a person confirmed, and the gender stored on a speaker profile |

**A gender purge does not clear a profile's gender.** `speaker_profile.predicted_gender` is set only
when a person confirms a gender, so it is a person's statement and not an inference. The
`inferred_gender` target leaves it in place, and it is not deleted by any purge. Only the values the
model inferred on individual speakers are removed.

**Confirmation.** The request must carry the literal `"confirm": "PURGE"`. The interface makes the
person tick a box and type `PURGE`. The API answers 422 to anything else.

**Switch first.** A target is refused with **409** `policy_still_enabled` unless its switch is off
at the purging layer or above, because otherwise new data would grow straight back. A purge counts
the layers from the instance down to the purging scope: an organization administrator can purge
once the organization or the instance has the feature off, and a person can purge their own data
once their own switch, their organization or the instance has it off. A person whose organization
turned a feature off can therefore still delete their own data, though they can no longer change
their own switch. The check fails closed, and the background task checks it again when it starts.

**Two passes.** The task deletes once, then repeats the same deletion about 60 seconds later. The
second pass catches a write that raced the switch (the write backstop caches for up to 10 seconds).
The task stays `in_progress` until the second pass ends. A cluster centroid document that the
first pass could not delete is handed to the second pass (its cluster is already gone from the
database, so only the first pass knows its id), which deletes and measures it again. If a store
could not be fully purged, the task ends `failed`: run the purge again.

**Backups and snapshots.** A purge deletes from the live database and search indexes only. Database
backups and OpenSearch snapshots keep their copies until they rotate out, so a restore can bring
purged voiceprints back. After restoring a backup, run the purge again.

**Who may purge what.**

| Scope | Who | Route | What it covers |
|---|---|---|---|
| Your organization | An organization administrator | `POST /api/org-admin/policy/purge` | Every member's data stamped with the organization |
| Yourself | Any signed-in user | `POST /api/privacy/me/purge` | Your own data in the active scope (the organization you are working in, or your personal workspace) |
| Personal workspaces | A super admin | `POST /api/admin/privacy-policy/purge` with `"scope": "personal"` | Every user's personal-workspace data, never an organization's |
| Everything | A super admin, **single-tenant deployments only** | The same route with `"scope": "all"` | Literally all speaker data on the instance. In a multi-tenant deployment (any active organization, or `TENANCY_MODE=multi`) this answers **403** `purge_scope_not_allowed`: a platform administrator must not destroy tenant data, and each organization purges its own |

### Destroying the voiceprints of specific files

There is one more scope, `files`, with no route of its own: it is what a retention schedule uses
to destroy the voiceprints of named recordings, whoever owns them. It runs through the same two
passes, residual check and audit event as every other purge, with three differences:

- **It never deletes a profile.** Each profile one of those speakers was linked to keeps its row,
  its name and its links. Its embedding is **recomputed** from the speakers it still has, once
  the purged speakers' voiceprint documents are confirmed gone; a profile left with no voiceprint
  has its embedding document erased (it is rebuilt when a voiceprint links to it again). If the
  deletion could not be confirmed, the embedding is erased rather than recomputed, so it can
  never average a deleted voice back in.
- **Every voiceprint of those files goes**, including one on a speaker a person linked to a
  profile; the speaker row, its name and its link stay. Those speakers leave the promoted
  clusters whose centroid averaged them in, and the centroids are rebuilt.
- **It does not depend on a privacy switch.** It is a retention destruction, recorded in the
  audit event as `purge_reason: "retention"` with `purge_scope.kind: "files"` and a
  `purge_scope.file_count` (never file names). Without that reason a `files` purge is refused.

**What a purge selects, and what it never touches.** Speakers belong to their recording's
organization (or personal workspace), profiles to the organization they are stamped with, and a
cluster to its members. A purge deletes voiceprint documents by the ids of those rows, because a
document written before the tenant backfill has no stamp: stamp-based deletion alone would miss it
in an organization purge and could reach it from a member's personal purge. An **organization**
purge additionally deletes (and measures) every document that carries the organization's own
stamp, which reaches documents the database has no row for (orphans, and documents keyed by the
old numeric speaker id). A personal, member or whole-instance-personal purge never deletes by stamp,
so a document with no stamp is out of its reach. A document stamped with the organization is the
organization's even if its speaker row says otherwise. Two edge cases follow from the same rule:

- A speaker match that joins a speaker in the purged scope to the same person's speaker in another
  scope is deleted (it is voice-derived data of the purged scope) and counted separately as
  `cross_scope_matches`. The other scope's speaker row is not modified.
- A cluster that holds speakers of two scopes (possible only for clusters created before the tenant
  gates) is not deleted: it loses the purged scope's members and its centroid is rebuilt from the
  rest (`cross_scope_clusters_trimmed`).

Another tenant's rows, profiles and documents are never touched.

**Measured and verified.** Each pass returns the exact count removed from each store (what
OpenSearch reports as deleted, never the number of ids asked for), then looks again, in a fresh
database session and after an index refresh, for what it was supposed to remove in the scope:
voiceprint-made identities, voiceprint suggestions, speaker matches, unpromoted cluster members,
profile embedding counters, and the speaker, profile and cluster documents of the scope's ids (for
`inferred_gender`: speakers that still carry an inferred gender). Every value must be **0**. A
non-zero value after the final pass makes the purge **fail** (`status` `failed`, audit outcome
`FAILURE`, reason `residual`); after the first pass it is recorded and the second pass gets to
finish it. A measure that could not be taken, for example because OpenSearch was unreachable, is
reported as **unverified**, never as zero, and also fails the purge.

**Read a purge back from the audit log.** Every purge writes one event per target
(`privacy.voiceprints.purge`, `privacy.gender.purge`) for each phase: requested, each pass
completed, aborted or failed. Open the events of the purge's task id (shown in the dialog) and read
the `details` of the completed passes:

| Field | Meaning |
|---|---|
| `task_id`, `phase`, `targets` | Which purge and pass, and what it was asked to delete |
| `scope` | `kind` (`organization`, `user`, `instance_personal`, `instance_all`) and the `organization_id` and `user_id` it covered |
| `counts.postgres` | `speaker_identities_reverted`, `speaker_links_removed`, `suggestions_cleared`, `identity_provenance_cleared`, `suggestion_details_cleared`, `speaker_matches_deleted`, `cross_scope_matches`, `speakers_unclustered`, `cluster_members_deleted`, `clusters_deleted`, `cross_scope_clusters_trimmed`, `promoted_cluster_members_removed`, `promoted_clusters_deleted`, `profiles_reset`, `statuses_refreshed`, `gender_speakers_cleared` |
| `counts.opensearch` | `speaker_docs_deleted`, `profile_docs_deleted`, `cluster_docs_deleted` |
| `residual`, `residual_ok`, `residual_unverified` | What the check found (all zeros when `residual_ok` is true) and which measures could not be taken |
| `reason` | `residual` when anything was left, `store_errors` when a store reported a failed delete |

The event's own fields carry the actor (`user_id` and the username), the organization stamp and, when
an administrator purged someone else's scope, `target_user_id`. The request event also records the
source IP and user agent. Events hold counts and ids only, never a name.

Every purge writes audit events (see below) and records counts only, never a name.

### Purging one profile

`PurgeScope(kind="profile", ...)` is the scope of one speaker profile (a consent withdrawal, a profile
delete, a profile expiry). It names the profile (row id for the live link, uuid for its document), and
the speakers linked to it **when the purge was requested**: a delete unlinks every speaker and a purge
reverts voiceprint-made links, so a selection by the live `profile_id` would find nothing by the second
pass. `organization_id` and `user_id` only stamp the audit event.

It deletes the profile's embedding document and the voiceprint document of every linked speaker, their
matches and voiceprint suggestions, the voiceprint-made identities pointing at the profile (reverted,
as the `voiceprints` target does), and removes the speakers from promoted and unpromoted clusters
(a cluster that also holds other speakers is rebuilt without them). It never deletes the profile row,
its name, its avatar or a person's own links. Speakers of a held or quarantined file are not in scope
(the same predicate as every scope) and are counted as `files_skipped_held` /
`files_skipped_quarantined`; the profile's averaged embedding goes regardless.

No privacy switch authorises this scope, so it needs an explicit `purge_reason`: `withdrawal` (the
withdraw route), `profile_delete` (the delete route) or `retention` (the sweep below). Any other
reason, or none, is refused. The two-pass run, the residual check and the status record are the
ones every other scope uses: that status record is the deletion report.

Profile lifecycle, the retention sweeps and the profile access log: [Privacy profile lifecycle and retention sweeps](./privacy-profile-lifecycle.md).
