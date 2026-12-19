---
title: Privacy presets
description: The three privacy presets (self-hosted default, US biometric, EU strict), every value each one writes, why, and the legal references to confirm with counsel
---

A preset writes a set of privacy settings in one step, after you have seen the difference. It is
not a mode: afterwards every value is an ordinary setting you can change, and the screen shows
"changed since applied" when any value no longer matches what the preset wrote.

:::note
Template material, not legal advice; counsel to confirm. Each legal reference below explains why
a value was chosen; it does not say that applying the preset makes a deployment compliant. The
hosted EU offer (EU region, EU representative, transfer mechanisms) is out of scope of the
open-source core.
:::

## What a preset does and does not do

![/settings > Privacy & data rights > Policy: Preview of what the US biometric preset changes](/img/screenshots/settings/privacy-presets-preview.png)

- **Self-hosted default** is today's behaviour: every feature on, every compliance control off.
  A fresh installation is already in this state; applying it again resets to it.
- The other two presets **switch compliance controls on**. They never switch on automatic deletion
  of recordings or chats. File retention and chat retention are shown as **recommendations** next
  to the preview, and you set them yourself in Settings, Data management and Chat, because deleting
  primary content in bulk is the operator's decision.
- Applying is two steps. "Preview" shows each value that would change (and any that cannot be
  written, with the reason), and a digest of that difference. "Apply" must send the digest back;
  if a setting moved after the preview the apply is refused (409 `preset_diff_changed`) and you
  preview again. Each written key is audited (`admin.settings.change`) and the apply is audited as
  `privacy.preset.apply`.
- A value your platform bounds forbid is skipped and listed, not forced.
- Raw voiceprint vectors are never exported, so no preset has an export-vector switch.

## Values

`SH` is the self-hosted default, `US` the US-biometric preset, `EU` the EU-strict preset. The same
values are asserted against the code by `test_privacy_presets_docs.py`.

| Setting key | SH | US | EU |
|---|---|---|---|
| `privacy.voiceprint_matching_enabled` | `True` | `True` | `True` |
| `privacy.gender_inference_enabled` | `True` | `True` | `False` |
| `privacy.voiceprint_upload_consent_required` | `False` | `True` | `True` |
| `privacy.profile_consent_required` | `False` | `True` | `True` |
| `privacy.profile_sharing_consent_required` | `False` | `True` | `True` |
| `privacy.voiceprint_lawful_basis` | `consent` | `consent` | `explicit_consent` |
| `privacy.upload_notice_key` | `voiceprint-upload-statement` | `us-biometric-release` | `eu-art9-explicit-consent` |
| `privacy.profile_notice_key` | `voiceprint-upload-statement` | `us-biometric-release` | `eu-art9-explicit-consent` |
| `privacy.voiceprint_retention_months` | `0` | `12` | `12` |
| `privacy.profile_inactivity_expiry_days` | `0` | `365` | `365` |
| `privacy.profile_expiry_action` | `erase_voiceprints` | `erase_voiceprints` | `delete_profile` |
| `privacy.consent_record_retention_days` | `0` | `1095` | `1095` |
| `privacy.dsr_response_days` | `30` | `45` | `30` |
| `privacy.dsr_log_retention_days` | `0` | `1095` | `1095` |
| `privacy.export_self_service_enabled` | `True` | `True` | `True` |
| `privacy.export_retention_hours` | `168` | `168` | `72` |
| `audit.content_access.enabled` | `False` | `True` | `True` |
| `gdpr.self_erasure_enabled` | `False` | `True` | `True` |

A value of `0` for a retention setting means keep. The EU-strict preset builds on the US-biometric
one and changes seven values: gender inference off, the lawful basis, the two notices, the expiry
action, the response time (back to 30 days) and the shorter export link life.

Voice identification itself (`privacy.voiceprint_matching_enabled`) stays on in all three: it is a
feature, and the controls decide under which consent it runs.

## Recommendations shown, not written

| Preset | Setting | Recommended |
|---|---|---|
| US biometric, EU strict | `files.retention_enabled` (Settings, Data management) | on, with a period you choose |
| US biometric, EU strict | `chat.retention_days` (Settings, Chat) | `365` |

## Why these values

**US biometric.** Written for the biometric-privacy statutes in the United States, which ask for
an informed written release before collection, a published retention schedule, and destruction when
the purpose is met or after a fixed time since last use.

- Consent required for each recording and for each profile, plus a separate consent before another
  user's shared profile is matched.
- The release notice `us-biometric-release` is served at the consent step.
- Retention: the per-recording voiceprints of profiles unused for 12 months are deleted; profiles unused 365 days have
  their voiceprints erased (the name stays). 365 days is the stricter of Texas (destruction within
  a year after the purpose expires) and Illinois (within three years of the last interaction).
- Consent records are kept 3 years (1095 days) after the subject is gone, as evidence. The request
  log likewise.
- 45-day response (California statute).
- Access log on and self-service erasure on, so views of a profile and deletion requests are
  possible and recorded.

References (counsel to confirm): Illinois BIPA, 740 ILCS 14/15(a) and (b); Texas Bus. & Com. Code
503.001; Washington RCW 19.375; California Civil Code 1798.105 and 1798.130.

**EU strict.** Written for the GDPR treatment of biometric data used to identify a person.

- `explicit_consent` as the lawful basis and the Art. 9 wording `eu-art9-explicit-consent` as the
  notice.
- Gender inference off (data minimisation, Art. 5(1)(c)).
- Withdrawing a profile's consent is as easy as giving it and deletes the voiceprints (Art. 7(3)).
- Expiry **deletes the profile**, not only its voiceprints (storage limitation, Art. 5(1)(e)).
- 30-day response (Art. 12(3)); a shorter 72-hour export link life.

References (counsel to confirm): Regulation (EU) 2016/679 Art. 5(1)(c) and (e), 6(1)(a), 7(3),
9(2)(a), 12(3), 15, 17 and 20.

Operator facts the preset cannot know (controller identity, EU representative, DPIA outcome,
international transfers) are yours: use the [templates](./index.md#templates).
