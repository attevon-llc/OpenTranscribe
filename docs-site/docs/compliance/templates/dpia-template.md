---
title: DPIA template (Art. 35, biometric identification)
description: A data protection impact assessment template for voice identification in OpenTranscribe, with the risks mapped to the controls that exist in the software
---

Template, not legal advice; counsel to review.

Processing that identifies a person from biometric data, on a large scale or as a systematic
activity, is on the usual list of cases that need a data protection impact assessment (GDPR Art.
35(3) and your supervisory authority's list). Cross-recording speaker identification creates a
voiceprint per person, so assume it does, and ask counsel. Switching the feature off
(`privacy.voiceprint_matching_enabled`) removes this activity.

The hosted EU offer (EU region, EU representative, transfer mechanisms) is out of scope of the
open-source core; its assessment belongs to that offer.

## 1. Description of the processing (Art. 35(7)(a))

| Item | Entry |
|---|---|
| Controller and contact | [ENTRY] |
| Nature | Voice in recordings is turned into a voiceprint (a numeric template). New speakers are compared to saved voiceprints. A match yields the person's name with a confidence score [DESCRIBE how your installation treats matches: shown as suggestions or applied above a threshold] |
| Scope | [how many people, which recordings, how often, how long kept] |
| Context | [who the people are, their relationship to you, what they expect, any vulnerable groups, children] |
| Purposes | Recognise a person across recordings; label what they say |
| Data | Voiceprint, name, consent record, inferred gender (when on). Stores: `os.speakers`, `pg.speaker_profile`, `pg.voiceprint_consent_record` |
| Recipients | None by default; [LIST IF CONFIGURED] |
| Retention | `privacy.voiceprint_retention_months`, `privacy.profile_inactivity_expiry_days`: [PERIOD] |

## 2. Necessity and proportionality (Art. 35(7)(b))

- **Lawful basis and condition.** Art. 6(1)(a) and Art. 9(2)(a) explicit consent: [CONFIRM OR GIVE
  ANOTHER Art. 9(2) CONDITION].
- **Is there a less intrusive way?** [for example, labelling speakers by hand; identification only
  inside one recording, which stores no voiceprint]. Switching cross-recording identification off
  keeps within-recording speaker separation.
- **Minimisation.** Only the voiceprint and the name are kept for identification. Gender inference
  is optional and off in the EU-strict preset.
- **Accuracy.** A match carries a confidence score; people can correct a name by hand.
  [DESCRIBE thresholds and review.]
- **Information.** The notice ([privacy notice template](./privacy-notice-template.md)) and the
  consent text ([consent wording](./consent-wording.md)).
- **Rights.** How each is answered: [data subject requests](../data-subject-requests.md).
- **Processors and transfers.** [LIST OR "none"].

## 3. Risks (Art. 35(7)(c)) and measures (Art. 35(7)(d))

Score likelihood and severity yourself. The right column is what the software provides; add what
you do around it.

| Risk to people | Control in the software | Setting | Your measures |
|---|---|---|---|
| Voiceprint created without the person's agreement | Consent required for each recording and for each profile; a profile without a consent is not matched | `privacy.voiceprint_upload_consent_required`, `privacy.profile_consent_required` | [ENTRY] |
| Consent cannot be shown later | Append-only consent records with who, when, purpose, basis, method and the exact text version and hash | n/a | [ENTRY] |
| The person cannot withdraw easily | Withdrawal from the same place as granting; it deletes the voiceprints and returns a deletion report | n/a | [ENTRY] |
| Kept longer than needed | Inactivity expiry of profiles; retention of voiceprints, consent records, exports and the request log | `privacy.profile_inactivity_expiry_days`, `privacy.voiceprint_retention_months`, `privacy.consent_record_retention_days` | [ENTRY] |
| Matching against another person's shared profile | A separate consent before a shared profile is matched | `privacy.profile_sharing_consent_required` | [ENTRY] |
| Unauthorised viewing of profiles | Role checks, 404 for what a user may not open, optional access log of who viewed, exported or deleted a profile | `audit.content_access.enabled` | [ENTRY] |
| A copy of the voiceprint leaves the installation | Exports never include raw voiceprint vectors; exports expire; downloads are logged | `privacy.export_retention_hours` | [ENTRY] |
| Voiceprint disclosed to an external provider | By default voiceprints are computed and matched inside the installation; text sent to an external AI provider excludes gender and is masked for a remote provider | see the data-flows annex | [ENTRY] |
| Inferred gender is wrong or unwelcome | Optional; shown only to the person working with the recording; excluded from external prompts; off in the EU-strict preset | `privacy.gender_inference_enabled` | [ENTRY] |
| Rights not answered in time | Request log with deadlines, one documented extension, overdue view | `privacy.dsr_response_days` | [ENTRY] |
| Data cannot be erased everywhere | Erasure engine with a measured receipt per store; backups rotate out; restores re-apply erasures | n/a | [ENTRY] |

## 4. Consultation (Art. 35(2), (9), 36)

- DPO advice: [ENTRY].
- Views of the people concerned or their representatives: [ENTRY OR REASON NOT SOUGHT].
- Prior consultation with the supervisory authority is needed if a high residual risk remains
  (Art. 36): [YES / NO].

## 5. Outcome

| Item | Entry |
|---|---|
| Residual risk | [LOW / MEDIUM / HIGH] |
| Decision | [PROCEED / PROCEED WITH CONDITIONS / DO NOT PROCEED] |
| Approved by, date | [NAME, DATE] |
| Next review | [DATE, and on any change to the processing] |
