---
title: Privacy and data rights, admin guide
description: How an administrator uses the Privacy and data rights settings screen - policy, presets, notices, consent overview, retention, requests and exports
---

Settings, System, **Privacy & data rights** (section id `privacy-data`). Everyone sees the tab
"My data" ([user guide](./user-guide.md)). Administrators also see **Policy**, **Consent**,
**Retention** and **Requests**. A super administrator can change things; an administrator sees the
policy locked.

:::note
Template material, not legal advice; counsel to review. The hosted EU offer (EU region, EU
representative, transfer mechanisms) is out of scope of the open-source core.
:::

By default every feature is on and every compliance control is off. Nothing here deletes
recordings or chats automatically unless you switch retention on yourself.

## Policy

![/settings > Privacy & data rights > Policy: Preset cards and switches](/img/screenshots/settings/privacy-policy-tab.png)
![/settings > Privacy & data rights > Policy: Preview of what the US biometric preset changes](/img/screenshots/settings/privacy-presets-preview.png)
![Privacy & data rights > Consent: Notice outdated badge](/img/screenshots/settings/privacy-consent-tab.png)
![Privacy & data rights > Retention: Controls with where-to-edit links](/img/screenshots/settings/privacy-retention-tab.png)
![Privacy & data rights > Requests: Overdue first, Record a request](/img/screenshots/settings/privacy-requests-tab.png)

### Presets

Three cards: self-hosted default, US biometric, EU strict ([values](./presets.md)).

1. Choose a card and **Preview**. The dialog lists each setting that would change (current value
   and new value), any setting that cannot be written and why, and the recommended
   file and chat retention, which are shown but never written.
2. **Apply** and confirm. If a setting changed after the preview, the apply is refused and you
   preview again.
3. Afterwards the screen shows the last preset applied and "changed since applied" when any of its
   values differs.

### Switches and numbers

The same screen edits each setting directly (a switch for on/off, a number with its allowed range,
a list for a choice). Every change is audited (`admin.settings.change`).

| Setting | Meaning |
|---|---|
| `privacy.voiceprint_matching_enabled` | Voiceprints are created and matched. Turning it off hides data; deleting it is a separate, irreversible action on this screen |
| `privacy.gender_inference_enabled` | Speaker gender is inferred |
| `privacy.voiceprint_upload_consent_required` | A recording is treated as opted out of voice identification unless its uploader recorded consent |
| `privacy.profile_consent_required` | A speaker profile is matched only with a recorded consent |
| `privacy.profile_sharing_consent_required` | Another user's shared profile is matched only with a profile-sharing consent |
| `privacy.voiceprint_lawful_basis` | Lawful basis written on a consent record when none is given |
| `privacy.upload_notice_key`, `privacy.profile_notice_key` | Which consent text is shown |
| `privacy.dsr_response_days` | Days to answer a request |
| `privacy.export_self_service_enabled` | People can export their own data |

Retention settings are on the Retention tab, below. If a platform operator has bounded a value,
saving a value outside the bound is refused (409 `bound_by_platform`) and a restricting switch
cannot be turned off.

### Notices and your own wording

Choose which of the three shipped notices is served with a recording's consent and with a
profile's consent. To use your own counsel-reviewed text instead, enter Markdown and a version
label, preview it (the SHA-256 of the text is shown) and save. Rules: a version label is never
reused for different text; deleting the override returns to the shipped template; a form open in
someone's browser cannot record agreement to words that have since changed. Details:
[consent wording](./templates/consent-wording.md).

## Consent

A table of speaker profiles and their consent state, newest first, filterable by state
(`unspecified`, `granted`, `withdrawn`). Each row shows the profile, its owner, restricted or not,
the purpose, the notice version agreed and when, and a badge **notice outdated** when the notice
in force has changed since. Open a row for the record history (every grant, decline and
withdrawal, with who recorded it, how and against which text version). Records are append-only.

Organization administrators get the same list for their organization (needs the `org.defaults`
capability).

## Retention

One table with every data type: the value, what happens when it is reached, and where to edit it.
Settings that belong to this screen are edited inline; the others (file and trash retention in
Data management, chat retention in Chat, self-service erasure and its delays in Content redaction,
legal acceptance retention in Legal) open their own section, because each setting has exactly one
editor. `AUDIT_LOG_RETENTION_DAYS` is an environment variable and is shown read-only.

| Control | What it does |
|---|---|
| `privacy.voiceprint_retention_months` | Deletes per-recording voiceprints of profiles unused for this long. 0 keeps |
| `privacy.profile_inactivity_expiry_days` | Expires a profile unused for this many days. 0 never. 30 to 3650 |
| `privacy.profile_expiry_action` | `erase_voiceprints` (the name stays) or `delete_profile` |
| `privacy.consent_record_retention_days` | How long a consent record is kept after its subject is deleted. 0 keeps |
| `privacy.dsr_log_retention_days` | How long a closed request is kept. 0 keeps |
| `privacy.export_retention_hours` | How long an export can be downloaded (1 to 720) |

A daily sweep applies these. Each setting and what it deletes is listed in the
[data inventory](./data-inventory.md) and the [retention schedule template](./templates/retention-schedule-template.md).

## Requests

The data subject request log ([how requests are handled](./data-subject-requests.md)). Overdue
requests come first.

- **Record a request** that arrived outside the app: kind, the person (an account, or free text
  for someone without one), a message and the date it arrived.
- **Open a request** to start it, extend it once with a reason, link an export, an erasure ledger
  entry or a consent record, and close it with an outcome and a note (a refusal needs a note).
- **Export for a person**: build the archive of an account or of one of their profiles, optionally
  linked to the request.

Organization administrators have the same three actions for their organization's members, and
their export covers only data stamped with that organization.

## Exports

An export is a JSON archive built by a background job. It lists metadata, transcripts, summaries,
speaker labels, profile metadata and consent records; it does not contain raw voiceprint vectors.
It is downloadable through a ten-minute link until `privacy.export_retention_hours` has passed,
then deleted. Building, downloading and expiry are audited. At most one export of the same kind is
active per person at a time.

The Audit events reference is on [Audit event types](../configuration/audit-event-types.md#audit-events).
