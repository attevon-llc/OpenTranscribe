---
title: Privacy controls internals
description: Reference for the voiceprint and inferred-gender policy, its enforcement points, the purge pipeline, the API routes, audit events and the data inventory
---

Reference for developers and operators. For what the two switches do and how to use them, see
[Privacy controls](../features/privacy-controls.md).

More detail, split by concern:

- [Enforcement points](./privacy-enforcement-points.md): where each switch is checked, and what it withholds.
- [Names, links and identity records from a voiceprint](./privacy-voiceprint-identity.md).
- [API reference](./privacy-api-reference.md) and [admin routes and audit events](./privacy-admin-api.md).
- [Purge, retention and profile lifecycle](./privacy-purge-and-retention.md).

## Layer rules

The first layer that is off is reported as `locked_by` (`platform`, `instance`, `organization`,
`user`, `consent` or `file`), so the interface can say who to ask. A user whose organization turned a
feature off sees their switch disabled with the reason, and the API refuses to change it
(409 `policy_locked`).

**Fail closed.** Every error path reads as "off". A platform resolver that raises, a policy read that
fails, a recording that cannot be found, or a consent hook that raises or returns anything but
`True` denies the feature rather than allowing it.

**Consent.** Core ships a consent **record** (issue #1132, migration v498): every grant, decline
and withdrawal of a recording's or a profile's consent is one append-only row of
`voiceprint_consent_record` (who recorded it, when, purpose, lawful basis, method, and for a grant the
notice key, version and hash). The record is evidence; the state the gate reads is a column on the
subject's row: `media_file.voiceprint_consent` for a recording and `speaker_profile.consent_state`
(`unspecified`, `granted`, `withdrawn`) plus `restricted_at` for a profile. The profile layer
excludes a profile from matching and from averaging when it is restricted, or when
`privacy.profile_consent_required` is on and its state is not `granted`; it is reported as
`locked_by: "profile"`. Both consent switches default to off. A record keeps its meaning after its
subject is deleted: a database trigger blanks what could identify the person, keeps the record until
`privacy.consent_record_retention_days`, and refuses every other change or delete.

An extension can still register a consent hook that must approve creating a voiceprint, and approve
letting someone other than the owner match against a saved profile. With no hook registered, the
hook layer allows. A denial by a hook is reported as `locked_by: "consent"` for voiceprints.

## Per-recording state: rollback and settings

**Averages.** A profile or cluster centroid never includes a voice from a `declined` recording, even
while that recording's document is still readable (an opt-out whose purge has not run, or failed).

**Requiring a statement.** The system setting `privacy.voiceprint_upload_consent_required`
(Settings, Privacy & Redaction, Redaction Policy tab, "Require a statement before voiceprints are
created") is off by default. When on, a recording is treated as `declined` unless it is `granted`.
Every existing recording is `unspecified`, so turning it on **hides the voiceprints of all existing
recordings**. It deletes nothing, and there is deliberately no automatic purge behind a settings
toggle.

**Rolling back.** The migration refuses to downgrade while any recording is `declined`, because an
older build ignores the column and would create voiceprints for opted-out recordings. List them with
the partial index `ix_media_file_voiceprint_declined`, or set `OT_ALLOW_CONSENT_DOWNGRADE=1` knowingly.

## Data inventory

What the two features store, and what each purge target removes.

| Data | Store | Created when | Hidden by | Deleted by |
|---|---|---|---|---|
| Speaker voiceprint (one per speaker in a recording) | OpenSearch speaker index (`speakers` alias, currently `speakers_v5`) | Speaker identification after transcription | Voiceprint switch | `voiceprints` |
| Profile embedding (average of a profile's voiceprints) | OpenSearch speaker index; `speaker_profile.embedding_count`, `last_embedding_update` | A speaker is linked to a profile | Voiceprint switch | `voiceprints` |
| Cluster centroid | OpenSearch speaker index; `speaker_cluster`, `speaker_cluster_member`, `speaker.cluster_id` | Cross-file clustering | Voiceprint switch | `voiceprints` (unpromoted clusters) |
| Speaker match | `speaker_match` | Matching a speaker against others | Voiceprint switch | `voiceprints` |
| Voiceprint-based name suggestion | `speaker.suggested_name`, `suggestion_source` (`voice_match`, `profile_match`), `confidence` | Matching | Voiceprint switch (when unverified) | `voiceprints` (when unverified) |
| Inferred gender and confidence | `speaker.predicted_gender`, `attribute_confidence`, `attributes_predicted_at` | The gender step, or the diarization engine | Gender switch | `inferred_gender` (when not confirmed) |
| Confirmed gender, named profiles, avatars, verified assignments | Database | A person's action | Never | Never by a purge; a profile and its avatar by deleting the profile |
| Consent record (who, when, purpose, basis, notice version) | `voiceprint_consent_record` | A grant, decline or withdrawal | Never | Pseudonymised when its file or profile is deleted; deleted by the retention sweep after `privacy.consent_record_retention_days`; an erasure keeps it without the person (de-attributed) |
| Export archive | Object store `exports/<user uuid>/`, row in `privacy_export` | A person or administrator requests an export | Never | The retention sweep after `privacy.export_retention_hours`; an account or organization-member erasure |

## For operators

- **Remote LLM speaker-ID prompts no longer receive the gender cross-reference.** The speaker-name
  step used to add a voice-versus-first-name comparison ("voice: female 92%") to its prompt. It now
  adds it only when the configured LLM is local (a loopback, private-network or compose-hostname
  endpoint); a remote provider gets the prompt without it, even with gender inference on. The
  check fails closed: any ambiguity reads as remote. Sending an inferred biometric attribute to a
  third party is a data-egress event, and this follows the same local-versus-remote rule as masked
  transcript text.
- **A community install has no organization layer.** `org.defaults` is off there, so
  `/api/org-admin/policy` and its purge route answer 404, and only the instance and user layers
  apply.
- **After upgrading an install that uses organizations,** run the tenant backfill described in
  [Upgrading to 0.6.0](../operations/upgrading-to-0-6-x.md#tenancy-mode). It also re-stamps the
  cluster documents of single-organization clusters that an earlier release rewrote without their
  organization. Clusters whose members span scopes stay unstamped until the next re-cluster.
