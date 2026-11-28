---
title: Privacy controls (voiceprints and inferred gender)
description: The restrict-only policy that decides whether speaker voiceprints may be created and matched and whether gender may be inferred, who can switch each layer off, what off does, and how to delete the stored data
---

# Privacy controls (voiceprints and inferred gender)

OpenTranscribe can recognize the same person across recordings by their voice, and it can infer a
speaker's gender from their voice. Both work on biometric-style data, so each has a switch. This
page explains the layers of that policy, what turning a switch off does, and the separate,
irreversible action that deletes the data a switch only hides. Routes, audit events, the data
inventory and enforcement details are in the
[privacy controls internals](../developer-guide/privacy-controls-internals.md).

## What the two switches control

| Switch | When on (the default) | When off |
|---|---|---|
| **Voiceprint matching** (cross-file speaker recognition) | Each speaker in a recording gets a voiceprint. New speakers are matched against saved voiceprints, name suggestions come from those matches, and speakers are grouped into clusters across recordings. | No voiceprint is created, stored, matched, suggested from or clustered. Speakers are still told apart **within** a recording (`SPEAKER_00`, `SPEAKER_01`), because that uses temporary data that is never stored. |
| **Inferred gender** | A model infers male or female for each speaker from the voice (and the speaker-name step may compare that with a first name). | Nothing is inferred, shown or used. A gender a person confirmed by hand is theirs and is kept. |

Gender inference is **on by default**. Wherever gender is shown or configured, the interface says
that it is inferred automatically from voice and can be turned off, and links to the switch.

## The layers

The policy is **restrict-only**: every layer can switch a feature off, and no layer can switch on
something a layer above it turned off. Any layer that is off turns the feature off.

| Layer | Who sets it | Where | Default |
|---|---|---|---|
| **Instance** | A super admin | Settings, Privacy & Redaction, **Redaction Policy** tab, card "Speaker recognition and inferred attributes" | Both on |
| **Organization** | An organization administrator | Settings, organization group, **Privacy policy** (managed editions only; a community install has no organizations) | Both on; inherits the instance |
| **User** | Each person | Voiceprint switch: Settings, Speaker Identification, "Recognize speakers across my recordings". Gender switch: the same page, Voice Attributes, "Predict gender from voice" | Both on |

A user whose organization or the instance turned a feature off sees their switch disabled with the
reason. Every error path reads as "off": if the policy cannot be read, the feature is denied.

## Per-recording voice identification (a fifth, narrower control)

Each recording carries its own voice identification state, set when it is uploaded and changeable by
its owner later. It is **restrict-only** like the layers above: it can turn voiceprints **off** for
one recording and can never turn on what the platform, the deployment, the organization or the
person has turned off. It is checked after those layers and before any consent hook, and is
reported as `locked_by: "file"`.

| State | Meaning |
|---|---|
| `unspecified` | Nothing was stated. This is every existing recording, and changes nothing |
| `granted` | The uploader stated that the speakers agreed. It is a recorded **claim**: OpenTranscribe stores the statement, when it was made and who made it, and does not verify it. It enables nothing by itself |
| `declined` | No voiceprints are created for this recording |

**At upload.** The wizard's Speakers step has an unchecked box, "I state that the speakers in this
recording agreed to voice identification". Checking it records `granted`; leaving it unchecked
records nothing. It is not shown while voiceprints are off for you. A batch upload applies the one
choice to every file. Uploads that skip the presigned flow (URL imports, watch sources, the in-browser
recorder) record `unspecified`.

**Opting a recording out later.** The owner (nobody else, not even an organization administrator)
can turn voice identification off for a recording from its speaker panel. That first records
`declined`, which stops new voiceprints at once , and then queues the file-scoped voiceprint purge with the reason `opt_out`. The purge
deletes the recording's voiceprint documents, recomputes each profile and cluster average from the
voices that remain, and is measured like every other purge. Names and links a person set themselves
are kept. Opting back in records `granted` but restores nothing: reprocess the speakers to create new
voiceprints.

**Requiring a statement.** The system setting "Require a statement before voiceprints are created"
(Settings, Privacy & Redaction, Redaction Policy tab) is off by default. When on, a recording is
treated as `declined` unless it is `granted`. Every existing recording is `unspecified`, so turning
it on **hides the voiceprints of all existing recordings**. It deletes nothing.

## What "off" does

Turning a switch off **hides data and stops new data. It never deletes anything.** Switching the
feature back on makes existing data visible again, and new recordings get voiceprints again.
Deleting is the separate [purge](#purging-stored-data).

- **Voiceprints off:** no voiceprint is created or matched, no name is suggested from a voice, speakers are not
  clustered across recordings, and a name that only a voiceprint supplied shows as the diarizer's
  label (`SPEAKER_00`) in the transcript, exports, captions, search and chat until a person names the speaker.
- **Gender off:** nothing is inferred, shown or used, and the gender comparison is dropped from the
  speaker-name prompt.
- **Always kept:** named speaker profiles, avatars, speaker assignments a person verified and
  genders a person confirmed. They are a person's statements, not inferred data.
- **Summaries already written** are stored as written and may still name a person a voiceprint
  identified. Regenerate the summary after turning voiceprints off to remove the name.
- **Remote AI providers** never receive the voice-versus-name gender comparison, even with gender
  inference on. A model on your own infrastructure does.

## Purging stored data

A purge deletes what a switch only hides. It is **irreversible**.

- **Targets:** voiceprints, inferred gender, or both. Voiceprints: the voiceprint documents, speaker
  matches and unpromoted clusters, and names and links a voiceprint made revert to unnamed.
  Inferred gender: the predicted gender and its confidence on speakers whose gender no person
  confirmed. Profiles, names a person typed or confirmed and avatars are kept.
- **Confirmation:** the dialog asks you to tick a box and type `PURGE`.
- **Switch first:** a target is refused unless its switch is already off at your level or above,
  otherwise new data would grow straight back. A person whose organization turned a feature off
  can still purge their own data.
- **Who may purge what:** an organization administrator purges the organization's data; any
  signed-in user purges their own data in the active scope; a super admin purges every user's
  personal-workspace data, or, in a single-tenant deployment only, everything on the instance.
- **Verified and audited:** the purge runs twice, about a minute apart, counts what each store
  removed, then checks that nothing is left. Anything left, or a check that could not be taken,
  fails the purge: run it again. Every purge writes audit events with counts and ids only, never a name.
- **Backups:** a purge deletes from the live database and search indexes only. A restored backup or
  OpenSearch snapshot can bring purged voiceprints back; run the purge again after a restore.

## Voiceprint retention (opt-in)

An operator can have voiceprints destroyed once nobody has used them for a set time. It is off by
default (`privacy.voiceprint_retention_months` is `0`); a value such as `24` turns on a daily sweep.
A voiceprint counts as used when a person links, unlinks or edits its profile, accepts or rejects a
suggestion for it, or an automatic match writes a link. Files held by a legal or organization hold
are never swept. The sweep removes voiceprints and recomputes each affected profile; it never deletes
a profile. How a file is judged due is in the
[internals](../developer-guide/privacy-controls-internals.md#voiceprint-retention-sweep).

## Related

- [Erase my account](../user-guide/erase-my-account.md) for self-service account erasure.
- [Speaker diarization](./speaker-diarization.md) for how speakers are detected.
- [Content redaction](./content-redaction.md) for the redaction floor an organization can add to.
- [Upgrading to 0.6.0](../operations/upgrading-to-0-6-0.md#privacy-controls) for what changes on an
  existing deployment.
