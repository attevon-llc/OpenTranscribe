---
title: Privacy notice template
description: A privacy notice template for an operator of an OpenTranscribe installation, covering recordings, transcripts, voiceprints, inferred gender, retention, rights and contacts
---

Template, not legal advice; counsel to review.

Replace every `[BRACKET]`, delete what does not apply, and have counsel review the result. The
hosted EU offer (EU region, EU representative, transfer mechanisms) is out of scope of the
open-source core; this template is for a self-hosted installation. The
[data inventory](../data-inventory.md) is the source for the lists below.

---

## Privacy notice for [SERVICE NAME]

Last updated: [DATE]. Version: [VERSION].

### 1. Who we are

[OPERATOR LEGAL NAME], [ADDRESS] ("we") operates this installation of OpenTranscribe. Contact for
privacy questions: [PRIVACY CONTACT]. Data protection officer, where one is appointed: [DPO].
EU or UK representative, where one is required: [REPRESENTATIVE OR "not applicable"].

### 2. What we process and why

| What | Why | Basis |
|---|---|---|
| Account details (name, email, role, sign-in data) | Provide your account | [BASIS] |
| Recordings you upload or record | Transcribe them and let you play them back | [BASIS] |
| Transcripts, summaries and search data made from them | Let you read, search and export | [BASIS] |
| Speaker labels and the names you give speakers | Tell speakers apart | [BASIS] |
| Voiceprints (biometric data) | Recognise the same person across recordings | [BASIS: consent / explicit consent] |
| Inferred gender of a speaker (when switched on) | Label speakers | [BASIS] |
| Chat questions and answers | Ask questions of your transcripts | [BASIS] |
| Audit records (sign-ins, changes, exports) | Security and accountability | [BASIS] |
| Requests you make about your data | Answer them and prove we did | [BASIS: legal obligation] |

### 3. Voiceprints

A voiceprint is a numeric profile computed from a voice. It identifies a person, so in many places
it is biometric data. We create and match voiceprints only [WHEN YOU, OR THE PERSON CONCERNED,
HAVE CONSENTED / DESCRIBE]. You can withdraw consent at any time from the same place you gave it;
withdrawing deletes the voiceprint. Recognition across recordings can be switched off for your
account at any time.

### 4. Inferred gender

[INCLUDE ONLY IF GENDER INFERENCE IS ON.] The software estimates a speaker's gender from voice or
name. It is an automatic guess, it is shown only to the person working with the recording, and it
is left out of any text sent to an external AI provider. You can switch it off for your account.

### 5. Who receives data

By default, nothing leaves our servers. [LIST EACH EXTERNAL SERVICE YOU CONFIGURED: cloud
transcription, LLM provider, email, sign-in provider, backup location, with the country and the
transfer mechanism.] Reference: the data-flows annex shipped with the software.

### 6. No model training

The software does not use recordings, transcripts or voiceprints to train any model. [CONFIRM FOR
EVERY EXTERNAL SERVICE YOU USE.]

### 7. How long we keep it

See our retention schedule: [SCHEDULE LOCATION]. In short: [SUMMARISE, for example "recordings and
chats until you delete them; voiceprints until you withdraw consent or 12 months after you last
interact with the profile; requests and consent records 3 years after the person is deleted"].

### 8. Your rights

You can ask us for access to, a copy of, correction of, deletion of, restriction of or objection to
our processing of your data, and withdraw consent. In the app: Settings, "Privacy & data rights",
"My data". Otherwise: [REQUEST CHANNEL]. We answer within [30 / 45] days. You can complain to
[SUPERVISORY AUTHORITY OR "the relevant authority"].

### 9. Security

[DESCRIBE: encryption in transit and at rest, access control, MFA, audit log, backups.]

### 10. Changes

[HOW YOU TELL PEOPLE.]
