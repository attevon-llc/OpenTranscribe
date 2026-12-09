---
title: Retention schedule template
description: A retention and destruction schedule template with one row per data type, the setting that controls it and the value each privacy preset writes
---

Template, not legal advice; counsel to review.

Some biometric-privacy statutes require a retention schedule to be published and followed. Copy
the table, fill the "Our period" column, publish it where your notice says it is
(`[SCHEDULE LOCATION]`), and make the settings match it. The hosted EU offer (EU region, EU
representative, transfer mechanisms) is out of scope of the open-source core.

Recordings and chats are **never deleted automatically unless you switch that on**; the presets
only recommend a period for them.

## Schedule

| Data type | Setting | Self-hosted default | US biometric | EU strict | Our period |
|---|---|---|---|---|---|
| Recordings and their transcripts | `files.retention_enabled`, `files.retention_days` | off (kept) | recommended on | recommended on | [PERIOD] |
| Deleted recordings (trash) | `files.trash_retention_days` | see Data management | unchanged | unchanged | [PERIOD] |
| Chat | `chat.retention_days` | 0 (kept) | recommended 365 | recommended 365 | [PERIOD] |
| Per-recording voiceprints of an unused profile | `privacy.voiceprint_retention_months` | 0 (kept) | 12 | 12 | [PERIOD] |
| Speaker profile unused | `privacy.profile_inactivity_expiry_days` | 0 (never) | 365 | 365 | [PERIOD] |
| What expiry does to a profile | `privacy.profile_expiry_action` | `erase_voiceprints` | `erase_voiceprints` | `delete_profile` | [ACTION] |
| Consent records after the subject is deleted | `privacy.consent_record_retention_days` | 0 (kept) | 1095 | 1095 | [PERIOD] |
| Closed data subject requests | `privacy.dsr_log_retention_days` | 0 (kept) | 1095 | 1095 | [PERIOD] |
| Export archives | `privacy.export_retention_hours` | 168 | 168 | 72 | [PERIOD] |
| Legal acceptance records | `legal.acceptance_retention_days` | see Legal | unchanged | unchanged | [PERIOD] |
| Audit records | `AUDIT_LOG_RETENTION_DAYS` (environment variable) | see deployment configuration | unchanged | unchanged | [PERIOD] |
| Backups | your backup rotation | n/a | n/a | n/a | [PERIOD] |

0 means keep (no automatic deletion). Where the default is "see ...", read the value from the
Retention tab of the admin screen, which shows every one of these side by side and links to the
section that edits it.

## Destruction

- Deleting a profile or withdrawing its consent deletes the voiceprints in the database and in the
  search index and returns a deletion report with counts and a verdict.
- An erasure produces a receipt that measures what is left in every store.
- Backups are not edited. Erased data leaves them as they rotate out, and a restore re-applies the
  erasures. State your rotation period above.
- A legal hold keeps a recording from deletion until the hold is released.

## Publish and follow

- Date and version the schedule.
- Review it at least yearly and whenever a setting changes.
- Keep your own evidence that the retention sweeps ran (the worker logs show each run).
