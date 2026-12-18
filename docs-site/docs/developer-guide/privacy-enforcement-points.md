---
title: Privacy enforcement points
description: "Where the voiceprint and inferred-gender switches are enforced: pipeline plan, stage gates, reads, exports, and the names and gender they withhold."
---

Part of [Privacy controls internals](./privacy-controls-internals.md).

## Where each switch is enforced

Each decision is taken for the owner and organization of the record in question (the recording or
profile), not for whoever is looking at it or whoever started a job.

| Where | What happens while voiceprints are off | What happens while gender is off |
|---|---|---|
| **Pipeline plan** (at upload and reprocess) | The speaker-recognition step is not scheduled. The pipeline view shows an informational notice: speaker recognition across recordings is off for this recording, speakers are still told apart within it. The diarizer is told not to return voiceprint vectors, so they never leave the worker. | The diarization engine is not asked for gender (`request_gender` is off). |
| **Entry gates** (every stage, fresh read, no cache) | Each stage that produces or uses a voiceprint checks again when it starts, so a recording already in flight when a switch flipped is stopped too. A stopped stage reports "skipped by policy", not an error. | The same check in the gender attribute task, the engine gender write and the speaker-name step. |
| **Write backstop** (every OpenSearch write) | Every write of a speaker, profile or cluster document is checked again. A refused write is logged once per scope and returns without writing. The answer is cached for 10 seconds per process, so a switch change reaches every process within 10 seconds. A failed check denies and is not cached. | Not applicable (gender is stored in the database, not in a voiceprint document). |
| **Reads and serialization** | Voiceprint-based name suggestions are not made. A stored suggestion that a voiceprint match wrote is left out of responses, with its confidence and detail, whoever verified the speaker (the name a person gave stays). Cluster lists are empty for that scope. A name that only a voiceprint match supplied is also left out of every speaker label (see [Where a voice-matched name is withheld](#where-a-voice-matched-name-is-withheld)). A transcript-derived AI suggestion is still offered. | Inferred gender is returned as `null` wherever a response embeds a speaker (see [Where inferred gender is withheld](#where-inferred-gender-is-withheld)). A profile's gender is voted on by confirmed genders only. |
| **Actions that would create or recompute voiceprints** | The cluster actions re-cluster, analyze outliers, promote, merge and split answer **409** `voiceprints_disabled` with `locked_by`. The admin profile-embedding repair answers the same when every profile is off, and otherwise skips the profiles that are off. | Not applicable. |
| **Batch jobs** | The admin v4 embedding migration, the consistency repair, the speaker merge task's voiceprint averaging, cluster tasks, profile rebuilds, retroactive matching and `batch_speaker_matching` skip scopes that are off and report a `skipped_by_policy` count. `batch_speaker_matching` also leaves out the speakers of a recording under a legal hold or in quarantine and logs how many. | The admin gender migration and the combined speaker analysis skip files whose owner or organization forbids it, and a forced reset leaves those files' values alone. |
| **Clusters** | A speaker is not placed in a cluster, and the cluster reads return nothing for the scope. | Gender no longer influences cluster joins or evictions unless a person confirmed it. |
| **Suggestions and the speaker-name LLM** | Profile and voice suggestions are not computed. | The voice-versus-name gender comparison is not added to the speaker-name prompt. |
| **Sharing** | Another user's profile that you can reach through a shared collection is dropped from your matching candidates when its owner's scope has voiceprints off, or when a consent hook denies sharing. | Not applicable. |

Plan previews follow the same rule as real recordings, with one difference in whose organization
counts. A request that names no recording, such as `GET /user-settings/pipeline` or the preview that
runs before you switch transcription providers, is judged in the organization the request is
working in, so a settings page never shows a speaker-recognition step as enabled while that
organization forbids it. A real recording is judged in the organization stored on its own row,
whichever organization the person who started the job has active.

One behavior is independent of the switches: the gender comparison is never added to the
speaker-name prompt for a **remote** LLM provider, even when gender inference is on; a local model
(a loopback, private-network or compose-hostname endpoint) still receives it.

**What stays visible.** Named speaker profiles, avatars, speaker assignments that a person verified
and genders that a person confirmed are user assertions, not inferred data. Switching a layer off
does not hide them, and a purge does not delete them.

**An admin migration run while a scope is off.** The v4 embedding migration skips files whose scope
has voiceprints off and reports `skipped_by_policy` when it finishes. After the new index goes live
it holds no voiceprints for those scopes. Their old documents stay in the preserved backup index and
are not restored. Rebuild them later, after switching the layer back on, with the existing
re-run speaker identification reprocess stage.

### Where a voice-matched name is withheld

A speaker's displayed name is a name a person typed or verified, or else a name a voiceprint match
suggested with high confidence. While voiceprints are off for a recording's owner and
organization, the second source is ignored everywhere a name is printed, and the speaker shows
under the diarizer's label (`SPEAKER_00`) until a person names it. Every place goes through one
function, `canonical_speaker_label_for_row` in `backend/app/services/privacy/redact_view.py`, which asks
the policy only when the voiceprint suggestion is what would decide the name:

- the file detail and the paginated segments, including `resolved_display_name`, `status_text`
  (the "High confidence match" line) and `resolved_speaker_name`; the status is now computed after
  the redaction, not before,
- the speaker list and detail,
- every transcript export (`txt`, `json`, `csv`, `md`, `srt`, `vtt`), the Word and PDF documents,
  the player captions and the subtitle downloads,
- the search index (chunks, and the digest and facts built from the same label, whenever they are
  rebuilt) and the speaker roster that chat resolves "who said ..." against.

A name a person typed or verified is not a voiceprint's and stays; a voice suggestion recorded on a speaker a person verified is not part of that name and is withheld too. Switching a voiceprint layer
on or off, for a person, an organization or the deployment, queues the existing debounced
re-index for the files whose name only a voiceprint supplied (and regenerates their facts), so the
search index follows the switch in both directions without waiting for another edit to the file.
Only a switch that actually changed value does this.

### Where inferred gender is withheld

While gender is off for a recording's owner and organization, a response never carries the
inferred value, wherever it embeds a speaker. A segment embeds its full speaker, so the speaker
list and each segment's speaker are redacted together, by one function
(`redact_response_speakers` in `backend/app/api/endpoints/files/transcript_view.py`). It covers:

- the file detail (`GET /files/{file_uuid}`),
- `GET /files/{file_uuid}/segments`,
- the response of a segment text edit (`PUT /files/{file_uuid}/transcript/segments/{segment_uuid}`),
- the response of a segment speaker reassignment (`PUT /transcripts/segments/{segment_uuid}/speaker`).

The stored attribute data keeps the inference under three keys of `attribute_confidence`: `gender`
(the model's confidence), `alignment` and `alignment_hint` (the voice-versus-first-name comparison,
which is itself derived from the inferred gender). All three are withheld together, and the
alignment fields the API serves (`gender_alignment`, `gender_alignment_hint`) disappear with them.
The [purge](./privacy-purge-and-retention.md#purge-pipeline) drops the same three keys.

Purge pipeline, Profile lifecycle, Privacy retention sweep, Profile access log, Voiceprint retention sweep: see [Privacy internals: purge, retention and profile lifecycle](./privacy-purge-and-retention.md).
