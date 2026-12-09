---
title: Records of processing template (Art. 30)
description: A GDPR Art. 30 records-of-processing template pre-filled with the processing activities of an OpenTranscribe installation
---

Template, not legal advice; counsel to review.

GDPR Art. 30(1) asks a controller to keep a record of its processing activities. This template is
pre-filled with what the software does; the rest (who you are, why, on what basis) is yours.
Delete the activities you do not run. The hosted EU offer (EU region, EU representative, transfer
mechanisms) is out of scope of the open-source core. The stores named below are those in the
[data inventory](../data-inventory.md).

## Controller

| Field | Entry |
|---|---|
| Controller | [OPERATOR LEGAL NAME, ADDRESS, CONTACT] |
| Joint controller | [IF ANY] |
| Representative | [IF REQUIRED] |
| Data protection officer | [IF APPOINTED] |

## Activities

For every activity: purposes, categories of people, categories of data, recipients, transfers
outside the EEA, time limits, and a general description of the security measures (Art. 30(1)(a)
to (g)).

### A1. Transcription of recordings

| Field | Entry |
|---|---|
| Purpose | [PURPOSE, for example "make meetings searchable"] |
| People | [for example employees, customers, participants in recordings] |
| Data | Audio or video, transcript text and timing, summaries, topic suggestions |
| Stores | `pg.media_file`, `s3.media.file_objects`, `pg.transcript_segment`, `os.transcripts`, `os.transcript_chunks`, `os.transcript_summaries` |
| Basis | [BASIS] |
| Recipients | None by default. [CLOUD TRANSCRIPTION OR LLM PROVIDER, if configured] |
| Transfers | [COUNTRY, MECHANISM, or "none"] |
| Time limit | `files.retention_days` (off unless you switch it on): [PERIOD] |

### A2. Speaker identification across recordings (biometric)

| Field | Entry |
|---|---|
| Purpose | Recognise the same person across recordings and suggest their name |
| People | Speakers in recordings |
| Data | Voiceprint (biometric data used to identify a person, special category), speaker name, consent record. Inferred gender when switched on |
| Stores | `pg.speaker`, `os.speakers`, `pg.speaker_profile`, `s3.media.avatars`, `pg.voiceprint_consent_record` |
| Basis | Art. 6(1)(a) and 9(2)(a) explicit consent [OR OTHER, with an Art. 9(2) condition] |
| Recipients | None |
| Transfers | None |
| Time limit | Until consent is withdrawn, or `privacy.profile_inactivity_expiry_days` after last use: [PERIOD] |
| DPIA | Required: see the [DPIA template](./dpia-template.md) |

### A3. Chat over transcripts

| Field | Entry |
|---|---|
| Purpose | Answer users' questions from their transcripts |
| Data | Questions, answers, cited excerpts |
| Stores | `pg.chat_conversation`, `pg.chat_message_source`, `pg.chat_project` |
| Recipients | The configured LLM provider. A local model keeps data on the installation; a remote provider receives masked excerpts |
| Time limit | `chat.retention_days`: [PERIOD] |

### A4. Accounts and access

| Field | Entry |
|---|---|
| Purpose | Authenticate users and control access |
| Data | Name, email, role, sign-in and MFA data |
| Stores | `pg.user`, `pg.organization_membership`, `pg.user_setting`, `redis.lockout` |
| Time limit | Life of account |

### A5. Security audit trail

| Field | Entry |
|---|---|
| Purpose | Security and accountability |
| Data | Who did what, when, from which address |
| Stores | `os.audit` |
| Time limit | `AUDIT_LOG_RETENTION_DAYS`: [PERIOD] |

### A6. Handling of data subject requests

| Field | Entry |
|---|---|
| Purpose | Answer requests and show that they were answered (Art. 5(2)) |
| Data | Request kind, dates, outcome, the person's message |
| Stores | `pg.data_subject_request`, `pg.privacy_export`, `s3.media.exports`, `pg.erasure_ledger` |
| Basis | Legal obligation |
| Time limit | `privacy.dsr_log_retention_days`, `privacy.export_retention_hours`: [PERIOD] |

## Security measures (Art. 30(1)(g), Art. 32)

[DESCRIBE, for example: encryption in transit and at rest, role-based access, MFA, audit log with
integrity protection, backups and their rotation, access to the host, patching. Reference your
security policy.]

## Review

Reviewed by [NAME] on [DATE]. Next review: [DATE].
