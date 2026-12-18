---
title: Privacy admin routes and audit events
description: Admin migration and consistency checks, purge routes and status, consent withdrawal, profile deletion and the audit events written.
---

Part of [Privacy controls internals](./privacy-controls-internals.md).

## Admin migration and consistency checks

The admin migration and consistency routes report what the policy makes a batch job skip. The
policy adds fields to existing routes and creates no new route.

`GET /embeddings/migration/status` (super admin) carries `policy_skipped`, so the admin sees what
a migration would skip before starting it:

```json
{
  "files_total": 240,
  "files_skipped": 31,
  "scopes_total": 12,
  "scopes_skipped": 2,
  "locked_by": ["organization"]
}
```

`files_total` counts completed recordings, and `files_skipped` those whose owner and organization
have voiceprints off. `locked_by` lists the layers responsible.

The v3/v4 migration no longer has a start route: an upgrading install reaches v5 through the
voiceprint upgrade, which re-embeds through `ot-engine` and applies the same scope policy.

## Purge routes and status

Request bodies for the three purge routes:

```json
{ "targets": ["voiceprints", "inferred_gender"], "confirm": "PURGE" }
```

`POST /admin/privacy-policy/purge` also needs `"scope": "personal"` or `"all"`. Each answers
**202**:

```json
{ "task_id": "3f6c1c0e-..." }
```

Errors: 409 `{"code": "policy_still_enabled", "targets": ["voiceprints"]}` (the listed targets are
still on); 403 `{"code": "purge_scope_not_allowed"}` (scope `all` in a multi-tenant deployment);
422 (`confirm` is not `PURGE`, or no target); 503 when the task could not be queued (nothing was
deleted).

`GET /privacy/purge/{task_id}` returns the status of a purge **you** started. Anyone else's, or an
unknown id, is a 404.

```json
{
  "task_id": "3f6c1c0e-...",
  "status": "completed",
  "counts": {
    "postgres": { "speaker_identities_reverted": 12, "speaker_matches_deleted": 40, "clusters_deleted": 17 },
    "opensearch": { "speaker_docs_deleted": 412, "profile_docs_deleted": 9, "cluster_docs_deleted": 17 }
  },
  "residual": { "speaker_identities_machine": 0, "speaker_docs": 0, "profile_docs": 0 },
  "residual_ok": true,
  "residual_unverified": [],
  "audit": [{ "event_type": "privacy.voiceprints.purge", "task_id": "3f6c1c0e-..." }]
}
```

`status` is `pending`, `in_progress`, `completed`, `failed` or `skipped`. `counts` is `null` until a
pass has finished, is grouped per store (`postgres`, `opensearch`) and sums both passes; the keys
are listed under [Read a purge back from the audit log](./privacy-purge-and-retention.md#purge-pipeline). `residual` is what
the latest pass measured afterwards; `residual_ok` is true only when everything was measured and
is zero, and anything left makes `status` `failed`. `audit` lists the audit events (one per
target) that record the purge.

## Withdraw consent, restrict, delete a profile

| Route | Body | Answer |
|---|---|---|
| `POST /privacy/profiles/{profile_uuid}/withdraw-consent` | `{"confirm": "WITHDRAW"}` | **202** `{"consent_record_uuid", "purge_task_id"}`. 422 for any other `confirm`. 404 for a profile the caller may not manage. 503: consent **is** withdrawn but the purge could not be queued; repeat the call |
| `PUT /privacy/profiles/{profile_uuid}/restriction` | `{"restricted": true \| false}` | `{"restricted", "restricted_at"}` |
| `DELETE /speaker-profiles/profiles/{profile_uuid}` | none | **202** `{"purge_task_id"}`. Was 204. 503 when an avatar object could not be deleted (nothing changed) or the report could not be queued (the profile is already deleted). 409 while a speaker of the profile is on a held file |

`GET /privacy/purge/{task_id}` is the deletion report of the last two: counts per store, the residual
and whether it verified clean. A client that used the 204 must now read the task id and follow it.

## Audit events

An organization administrator sees the organization's events in **Settings, organization
group, Audit log** (titled "Organization audit log"; managed editions with the `org.audit_logs`
capability, route `GET /org-admin/audit-logs`). Five of the events below are stamped with the organization, so they
appear there and in its event filter: `org.policy.change` ("Changed the privacy policy"),
`privacy.voiceprints.purge` ("Deleted stored voiceprints"), `privacy.gender.purge` ("Deleted
inferred gender data"), `privacy.labels.resync` ("Rebuilt search speaker labels after a
voiceprint switch changed") and `privacy.identity_source.reverify` ("Re-verified the speaker
names the 0.6.0 upgrade marked as voiceprint-made").

| Event | When |
|---|---|
| `admin.settings.change` | An instance switch changed (setting name, old and new value) |
| `org.policy.change` | An organization policy `PATCH` (field names only; stamped with the organization) |
| `privacy.voiceprints.purge`, `privacy.gender.purge` | One event per target for each phase of a purge: requested, each pass completed, aborted or failed. The completed passes carry the `purge_scope`, the exact counts per store and the residual check (see [Read a purge back from the audit log](./privacy-purge-and-retention.md#purge-pipeline)). Counts and ids only; stamped with the organization when there is one |
| `privacy.consent.withdraw` | A profile's consent was withdrawn (consent record uuid and purpose; stamped with the organization; the owner is the target when an administrator acted). The purge it queues writes the purge events above, with `purge_reason` `withdrawal` and `purge_scope.kind` `profile` |
| `privacy.profile.restrict` | A profile was restricted or released (`restricted`) |
| `speaker_profile.delete` | A profile was deleted: `reason` is `owner` or `retention`, and the speaker count. Always recorded. The matching purge events carry `purge_reason` `profile_delete` or `retention` |
| `content.speaker_profile.view` | A profile, or the profile list, was read. Opt-in (see [Profile access log](./privacy-profile-lifecycle.md#profile-access-log)) |
| `audit.records_pruned` | Also written by the audit retention sweep: `indices_deleted` lists the OpenSearch audit indices it deleted |
| `privacy.file_consent.change` | A recording's voice identification state changed (file id, old and new state, `via`). Never a file name |
| `privacy.labels.resync` | A voiceprint switch changed and the speaker labels in the search index are being rebuilt. Written when the rebuild is requested and again when it finishes. `details` hold the switch, its previous and new value, the scope, and the counts of files selected, queued, already pending and failed. An unfinished rebuild is marked incomplete and retried by the periodic search maintenance. Never names a person or a file |
| `privacy.identity_source.reverify` | The speaker-name re-check (`python -m app.scripts.reverify_identity_sources`) ran: it re-tested the voiceprint marks the 0.6.0 upgrade wrote and, when applied, returned the unfounded ones to unknown. `details` hold `phase` (`dry_run` or `applied`), the scope, the counts, the upgrade's own record and the ids of the speakers changed. Stamped with the organization for an organization-scoped run. Never names a person |
