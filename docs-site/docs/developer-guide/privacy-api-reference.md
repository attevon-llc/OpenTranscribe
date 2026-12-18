---
title: Privacy API reference
description: Routes for the effective policy, a recording's voice identification, the personal switches, and the instance and organization layers.
---

Part of [Privacy controls internals](./privacy-controls-internals.md).

## API reference

All routes are under `/api`. Request and response shapes are in `backend/openapi.json`.
Error bodies that carry a `code` look like `{"detail": {"code": "...", ...}}`.

### Effective policy

`GET /privacy/effective` (any signed-in user). Optional query `file_uuid`: the answer is for that
recording's owner and organization. A recording you cannot see, or one that does not exist, is a
404 exactly like the file page. Without it, the answer is for you in your active organization.

```json
{
  "organization_uuid": "5b1f0c7e-...",
  "voiceprint_matching": { "enabled": false, "locked_by": "organization" },
  "gender_inference": { "enabled": true, "locked_by": null }
}
```

`organization_uuid` is `null` for personal scope. `locked_by` is `null` exactly when `enabled` is true.

### A recording's voice identification

`PATCH /files/{file_uuid}/voiceprint-consent` with `{"state": "granted" | "declined"}` (the owner only;
anyone else, or an unknown file, is a 404; refused under a support grant). Answer:

```json
{
  "state": "declined",
  "previous_state": "granted",
  "changed": true,
  "purge_task_id": "0b2c...",
  "reprocess_to_create_voiceprints": false
}
```

`declined` always queues the purge (a repeated `declined` is how a lost purge is retried; poll
`GET /privacy/purge/{purge_task_id}`). If the purge cannot be queued the state is saved and the answer
is 503. `POST /files/prepare` accepts `voiceprint_consent` (`granted` or `declined`; 422 otherwise) and
`POST /files/complete` accepts the same field but **only restricts**: `declined` is applied, `granted`
never widens what prepare recorded and is ignored, not refused, because clients retry complete. The file
detail response carries `voiceprint_consent` and `voiceprint_consent_at`. `GET|PUT /admin/privacy-policy`
gain `voiceprint_upload_consent_required`.

### Your own voiceprint switch

`GET /privacy/me` and `PUT /privacy/me`. Refused under a support-access grant.

```json
{ "voiceprint_matching_enabled": true, "locked_by": null }
```

`PUT` takes `{"voiceprint_matching_enabled": false}` (a real boolean; `"no"` or `0` is a 422) and
returns the same shape. `locked_by` is `platform`, `instance` or `organization` when a layer above
you has the feature off; `PUT` then answers 409 `{"code": "policy_locked", "locked_by": "..."}`.

### Your own gender switch

The gender switch is the existing per-user speaker attribute setting, `GET /user-settings/speaker-attributes`
and `PUT /user-settings/speaker-attributes`. Both resolve for the organization the request is working
in (the personal workspace when there is none).

```json
{
  "detection_enabled": true,
  "gender_detection_enabled": false,
  "gender_locked_by": "organization",
  "show_attributes_on_cards": true,
  "auto_llm_speaker_identification": true
}
```

`gender_detection_enabled` is the **effective** value: it is false when a layer above you forbids
gender inference, whatever you chose, and also false when you turned it off yourself. Your stored
choice is untouched, so it applies again once the restriction is lifted. `gender_locked_by` is
`platform`, `instance`, `organization` or `null`. Your own switch is never reported as a lock, so it
is `null` when only you turned the feature off. It is read-only: a `PUT` ignores it, and a `PUT`
stores your choice even while a layer above has the feature off (unlike the voiceprint switch, it
does not answer 409).

### Instance layer (super admin)

`GET /admin/privacy-policy` and `PUT /admin/privacy-policy`.

```json
{ "voiceprint_matching_enabled": true, "gender_inference_enabled": true }
```

`PUT` is partial (send either or both; at least one is required, and values must be booleans). Each
changed switch is audited as `admin.settings.change`.

### Organization layer (organization administrator)

`GET /org-admin/policy` and `PATCH /org-admin/policy`. The organization is always the caller's own;
there is no organization parameter. Gated by the `org.defaults` capability: when it is off the route
answers 404, even for a platform superuser. Refused under a support-access grant. A community
install has no organizations, and the capability is off, so these routes answer 404 there.

```json
{
  "voiceprint_matching_enabled": true,
  "gender_inference_enabled": true,
  "instance": { "voiceprint_matching_enabled": true, "gender_inference_enabled": true },
  "effective": {
    "voiceprint_matching": { "enabled": true, "locked_by": null },
    "gender_inference": { "enabled": true, "locked_by": null }
  },
  "redaction_floor": {
    "forced_categories": [],
    "forced_pii_entities": [],
    "forced_custom_words": [],
    "force_toxicity_threshold": null,
    "force_export_redacted": false,
    "force_redact_before_llm": false
  },
  "updated_at": null
}
```

`voiceprint_matching_enabled` and `gender_inference_enabled` are the organization's own switches;
`instance` shows what the deployment allows (a switch the operator turned off cannot be turned on
here); `effective` is what applies once the layers above are counted. `updated_at` is `null` until an
administrator saves a policy. `redaction_floor` is `null` while the `redaction.policy` capability is
off for the request.

The organization privacy panel (Settings, organization group, **Privacy policy**) also edits the
organization's redaction floor when `redaction.policy` is on; the same floor can be set
through this API. The stored floor is combined with the deployment's floor (strictest wins).

`PATCH` is partial and needs at least one field: `voiceprint_matching_enabled`,
`gender_inference_enabled` and/or `redaction_floor`. Sending `redaction_floor` while
`redaction.policy` is off answers 404. A floor can only **add** to the deployment's floor (see
[Content redaction](../features/content-redaction.md)). Validation errors are 422: categories must be
`pii`, `toxicity` or `profanity`; PII entities must be supported entities; custom words are at most
200 words of at most 100 characters; the toxicity threshold is between 0 and 1 (an explicit `null`
clears it); other floor fields do not accept `null`. Each `PATCH` writes an `org.policy.change`
audit event listing field **names** only, never values, because a custom word can be sensitive.
