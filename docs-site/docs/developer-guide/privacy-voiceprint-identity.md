---
title: "Privacy: names, links and identity records from a voiceprint"
description: What a voiceprint created (names, links, suggestions, identity records) and what turning the switch off hides or keeps.
---

Part of [Privacy controls internals](./privacy-controls-internals.md).

## Names and links a voiceprint made

A voiceprint can name a speaker on its own: an automatic match at upload, a retroactive match
after you name another speaker, or a cluster join. Such a row looks exactly like a name a person
confirmed, so every speaker records **who wrote its name and profile link** (`identity_source`):

| Recorded as | Meaning | While voiceprints are off | A purge |
|---|---|---|---|
| `voiceprint` | A voiceprint wrote the name and the profile link | The name, its "verified" mark and the link are hidden; the speaker shows its diarizer label | Reverted to unnamed, unlinked and unverified |
| `voiceprint_link` | A voiceprint added only the link, to a name that was already there | The link, and the voice suggestion and match confidence that came with it, are hidden; the name stays | The link is removed together with that suggestion and confidence; the name and its verified mark stay |
| `human` | A person typed, accepted, assigned or confirmed it, or promoted a cluster to a profile | The name, mark and link are never hidden; a voice suggestion left on the speaker is | The identity is not touched; a voice suggestion left on the speaker is cleared |
| none | Written before 0.6.0, or never named | The same as `human` (treated as a person's) | The same as `human` |

What a person does overrides what a machine did. Typing a name, accepting a suggestion, assigning
or creating a profile, verifying, batch-verifying and promoting a cluster make the identity
`human`. Skipping a voice suggestion in the Inbox only marks it reviewed: the suggestion stays a
voiceprint's, so it is hidden while voiceprints are off and a purge clears it (the speaker returns
to the Inbox), unlike accepting it. Renaming a profile renames only the speakers whose link to it
is visible, so a link a voiceprint made does not receive the new name while it is hidden.
Clearing a name keeps a machine link as a link (`voiceprint_link`). Unassigning, rejecting
or deleting a profile removes the link and leaves whatever name remains as unknown. Merging two
speakers keeps the survivor's own name, link and origin: a merge does not confirm a machine's
name.

Hidden means hidden in what is shown, not deleted: the speaker list and the speaker name
directory (the gallery and chat speaker pickers; a hidden name is listed under the diarizer label
only when unlabeled speakers are requested), a profile's occurrences (a recording whose only link
is a machine's is not an occurrence while voiceprints are off), the "other recordings" list of a
speaker and its administrator debug twins (each recording is judged by its own recording's switch,
and the match confidence is withheld), the speaker preview, the speaker-merge notification,
topic-suggestion prompts, exports, captions, the search index and every other place a name is
printed. Turning voiceprints back on shows them again.

### What else is recorded about an identity and a suggestion

The database keeps the full provenance of what is on a speaker, not only whether a person or a
voiceprint wrote it. Each speaker records, for its **current** identity:

| Recorded | Meaning |
|---|---|
| `identity_source_at` | When the current source was recorded |
| `identity_source_user_id` | The person who made or confirmed it. Empty when a task wrote it (a voiceprint match, a cluster join) or when the account has since been deleted |
| `identity_source_detail` | Where it came from. A person: how (`typed`, `accepted_suggestion`, `profile_assigned`, `profile_created`, `batch_assign`, `cluster_promoted`, `cluster_merged`, `created`, `confirmed`) and, when they accepted a pending suggestion, which one (its source and confidence, and for an AI guess the provider and model). A voiceprint: `voice_match`, `profile_match`, `profile_propagation` or `cluster_join` with the confidence, the threshold it had to clear, the matched profile or speaker (ids), the embedding model and the task |

and, for the **recommendation** in `suggested_name` / `suggestion_source`, `suggestion_detail`:
a voice or profile match (the same match record) or an AI guess (provider, model, confidence, the
task). An AI guess is only ever stored as a suggestion; it is never applied by itself.

These hold ids and identifiers only: no name and no transcript text, and they are never written to
the search index or sent to a language model. The speaker API returns them read-only as
`identity` (`source`, `at`, `by`, `detail`) and `suggestion` (`source`, `confidence`, `detail`).
`by` names the person only to the file's owner, to an administrator of the file's organization and
to a platform administrator whose reach covers the file: in a single-tenant deployment any
administrator, in a multi-tenant deployment only under a support-access grant for the file's
tenant (the use is recorded like any other platform access). A platform administrator who reaches
a file through an ordinary share gets `source` and `at` only, like anyone else who can see the file.
When the person's account is being erased (the account row can outlive the request while a legal
hold lasts), `by` is `{"erased": true}` with no id, name or email.

They follow the identity they describe. While a file's voiceprints are off, the record of a
`voiceprint` or `voiceprint_link` identity (it names the profile or speaker the voice matched) and
the detail of a voice suggestion are hidden with the name and link: `identity` is empty and the
suggestion is gone, also when the suggestion sits on a speaker a person verified (new voice
suggestions are not recorded on such a speaker; older ones are hidden and purged all the same).
A person's own identity record is never hidden. A purge clears them in the same statement
that reverts the identity or removes the voice suggestion, counts them
(`identity_provenance_cleared`, `suggestion_details_cleared`) and checks that none are left
(`speaker_identity_provenance`, `voiceprint_suggestion_details`); a person's identity record, and the
detail of an AI suggestion, stay. The record of an identity a person made keeps no voice
comparison either: when they accept a voice suggestion it notes only that the suggestion was a
voice match, not its similarity score. Reverting an identity to unknown (unlinking, rejecting, deleting
a profile) forgets the record with it.

**These columns are the current state, not a history.** Only the latest source, time, person and
origin are kept on the speaker row. The append-only history of who changed which name and when is
kept separately: open **History** under a speaker in the speaker editor, or call
`GET /api/speakers/{speaker_uuid}/identity-history`. Identities that existed before 0.6.0 have no time or person; the identities
the upgrade recognised as voiceprint-made carry `{"origin": "v449_backfill"}`. An administrator
can re-check those marks against today's data, and return the unfounded ones (or all of them) to
unknown, with `python -m app.scripts.reverify_identity_sources`; see
[Upgrading to 0.7.0](../operations/voiceprint-upgrade.md#re-check-the-speaker-names-the-060-upgrade-marked-as-voiceprint-made).

**Not covered.** Summaries, topic suggestions and other text a language model wrote earlier can
contain a name that a voiceprint supplied. That text is model output, not a label, so switching
voiceprints off does not rewrite it; regenerate the summary while voiceprints are off to get one
without the name. Names on recordings that existed before 0.6.0 follow the upgrade rule in
[Upgrading to 0.6.0](../operations/upgrading-to-0-6-x.md#which-existing-speaker-names-count-as-voiceprint-made).

## What off hides, and what it keeps

When voiceprints are off for a recording, a speaker name that a voiceprint match wrote is replaced by
the generic speaker label (for example `SPEAKER_00`) everywhere the name would be shown or searched:

- the transcript, exports and captions,
- the speaker list and the gallery speaker chips, and filtering by speaker,
- chat's "who said" lookup,
- the speaker labels and summary text in the search index,
- the speaker-detection prompts,
- profile appearance counts.

A profile link that a voiceprint added is hidden and not counted. A name a person typed, accepted or
confirmed is **never** hidden, with or without a machine-added link. Nothing is deleted by hiding:
turning the switch back on shows everything again.

Hiding is immediate in responses. The search index is rebuilt in the background (usually within
minutes, longer for a very large library); if the rebuild cannot run, the periodic search
maintenance finishes it. The rebuild is recorded as the `privacy.labels.resync` audit event (see
[Audit events](./privacy-admin-api.md#audit-events)).

### Summaries already written

Summaries and topics that a language model generated earlier are stored as written and may still
name a person whom a voiceprint identified. Their copy in the search index and in chat is masked
while voiceprints are off, but the stored text is not rewritten. To remove the name from the stored
text, regenerate the summary after turning voiceprints off. Only the full name recorded on the
speaker is masked, not a first name on its own. The re-check command above lists the recordings
with a stored summary and a voiceprint-made speaker name (`summary_file_uuids`), so an
administrator knows which summaries to regenerate.
