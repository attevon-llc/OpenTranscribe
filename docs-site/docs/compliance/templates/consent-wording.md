---
title: Consent wording
description: The three consent texts the app serves, their versions, where each is used, how a consent record names the exact text, and how to replace one with your own wording
---

Template, not legal advice; counsel to review.

The app serves three consent texts. A consent record names the text a person agreed to by key,
version and the SHA-256 of the exact words shown, so old evidence keeps describing the words the
person saw even after you change them.

The hosted EU offer (EU region, EU representative, transfer mechanisms) is out of scope of the
open-source core; a text you adopt for it needs its own review.

## The shipped texts

![/settings > Privacy & data rights > Policy: Replacing a consent notice with your own text](/img/screenshots/settings/privacy-notice-override.png)

| Notice key | Version | Purpose | Used by | Written for |
|---|---|---|---|---|
| `voiceprint-upload-statement` | 1 | `voiceprint_create` | Upload step "speakers" (default) | A statement by the uploader that the speakers agreed. Not a consent from the speakers |
| `us-biometric-release` | 1 | `cross_recording_identification` | Upload and profile consent in the US-biometric preset | A written release for the US biometric-privacy statutes (Illinois, Texas, Washington, California) |
| `eu-art9-explicit-consent` | 1 | `cross_recording_identification` | Upload and profile consent in the EU-strict preset | Explicit consent under GDPR Art. 6(1)(a) and 9(2)(a) |

The texts are English only and contain bracketed placeholders (operator name, contact, retention
period, recipients, request channel). They are templates: **adopt them by replacing the
placeholders and having counsel review them**, or write your own. The full text of each is in the
repository under `backend/app/privacy_templates/` (a Markdown file whose front matter holds the
version listed above).

Each text covers: who asks, what is collected (a voiceprint), why (recognise the person across
recordings and label what they say), how long, who sees it, the inferred-gender disclosure, the
person's rights and how to withdraw (withdrawing deletes the voiceprint), and a statement that the
software does not use recordings or voiceprints to train any model.

## Which text is shown where

Two settings choose the text: `privacy.upload_notice_key` (shown with a recording's consent) and
`privacy.profile_notice_key` (shown when a consent is recorded for a speaker profile). The
[presets](../presets.md) set them; you can also set them by hand. The consent is only asked for
when `privacy.voiceprint_upload_consent_required` or `privacy.profile_consent_required` is on.

## Replacing a text with your own

Settings, System, "Privacy & data rights", tab "Policy": choose the notice, enter your Markdown
and a version label (up to 32 characters, text up to 20000 characters), preview it and save. Only a
super administrator can do this. The change is audited as `privacy.notice.change`.

- A version label is never reused for different words, even after you delete the override
  (409 `version_exists`). Use a new label for each wording.
- Deleting the override returns to the shipped template.
- A form left open in a browser tab cannot record agreement to words that have since changed: the
  server refuses it (409 `consent_notice_outdated`) and the page refetches the current text.
- The SHA-256 is over the exact UTF-8 bytes of the Markdown body that is shown, so you can
  recompute it from what was displayed.

## Wording that must never be claimed

The upload statement is the **uploader's statement** that the speakers agreed. The software does
not verify it, and the text must not say that consent was verified. If you write your own upload
text, keep that.
