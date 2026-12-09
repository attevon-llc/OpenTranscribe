---
title: Compliance overview
description: The privacy and data-rights controls of OpenTranscribe, the compliance documents that go with them, and what is out of scope of the open-source core
---

OpenTranscribe ships the controls an operator needs to meet privacy and biometric-data rules, and
documents to fill in for the parts only the operator can state.

:::note
Template material, not legal advice; counsel to review. The hosted EU offer (EU data region, EU
representative, transfer mechanisms, platform-level enforcement) is **out of scope of the
open-source core** and is not covered here.
:::

## How it is set up

- **Self-hosted default: every feature is on** (cross-recording speaker identification,
  voiceprints, inferred gender). Every compliance control exists and works, and each is **off or
  permissive until you switch it on**.
- **Presets** switch the right controls on in one step: US biometric and EU strict
  ([presets](./presets.md)). They write ordinary settings, which you can change afterwards.
- **Recordings and chats are never deleted automatically** unless an administrator switches
  retention on. Presets only recommend a period.
- One screen holds it all: Settings, System, "Privacy & data rights"
  ([admin guide](./admin-guide.md)); people manage their own data in its "My data" tab
  ([user guide](./user-guide.md)).

## Pages

| Page | For |
|---|---|
| [Admin guide](./admin-guide.md) | Administrators: policy, consent, retention, requests |
| [User guide](./user-guide.md) | Everyone: my consent, exports, requests, profiles |
| [Data inventory](./data-inventory.md) | Every category of personal data, where it is, why, how long |
| [Data subject requests](./data-subject-requests.md) | How access, erasure, rectification, restriction and objection are handled |
| [Presets](./presets.md) | The three presets and every value they write |

## Templates

Fill these in for your own deployment. Each starts "Template, not legal advice; counsel to review."

| Template | Use |
|---|---|
| [Privacy notice](./templates/privacy-notice-template.md) | The notice you publish to the people whose data you process |
| [Retention schedule](./templates/retention-schedule-template.md) | One row per data type with the setting that controls it |
| [Records of processing (Art. 30)](./templates/records-of-processing-template.md) | Pre-filled with the software's processing activities |
| [DPIA (Art. 35)](./templates/dpia-template.md) | Voice identification, with risks mapped to controls |
| [Consent wording](./templates/consent-wording.md) | The consent texts the app serves and their versions |

## Related

- [GDPR erasure and receipts](../operations/gdpr-erasure.md)
- [Privacy controls (voiceprints and inferred gender)](../features/privacy-controls.md)
- [Privacy controls internals](../developer-guide/privacy-controls-internals.md)
- [Legal documents and operator responsibilities](../legal/legal-documents.md)
