---
title: Data inventory
description: Every category of personal data OpenTranscribe stores, where it lives, why, how long it is kept, what deletes it and where it can leave the deployment
---

This page lists every category of personal data an OpenTranscribe installation stores. It is the
starting point for a records-of-processing entry, a privacy notice and a DPIA (see the
[templates](./index.md#templates)).

:::note Scope
Template material, not legal advice; counsel to review. The hosted EU offer (EU data region, EU
representative, transfer mechanisms) is **out of scope of the open-source core** and is not
described here. This page covers a self-hosted installation.
:::

## How to read the table

- **Store** is the key the erasure engine uses (`erasure_receipt.inventory.STORES`). Every store an
  erasure touches, and measures afterwards, is named here, so this page and the
  [erasure receipt](../operations/gdpr-erasure.md) speak about the same things. A unit test
  (`test_data_inventory_docs.py`) fails when a store or a retention setting is missing from this
  page or when this page names one that does not exist.
- **Lawful basis** is left for the operator. The software cannot know why you process the data;
  fill the column in your own copy. The software records a lawful basis only on a voiceprint
  consent record (default `consent`, `privacy.voiceprint_lawful_basis`).
- **Retention control** is the setting that bounds the time. "life of account" means the data stays
  until its owner, or an administrator, deletes it or the account. Settings named
  `privacy.*` are edited under Settings, System, "Privacy & data rights"; the others are edited in
  the section named in the [admin guide](./admin-guide.md#retention).
- **Recordings and chats are never deleted automatically unless an administrator switches that on.**
  Presets only recommend a retention period for them ([presets](./presets.md)).
- **Third parties.** By default nothing in the table leaves the deployment. What can leave it
  (optional cloud transcription, an external LLM provider, update checks, usage reports) and under
  which setting is in the
  [data-flows annex](https://github.com/attevon-llc/OpenTranscribe/blob/master/backend/app/legal/documents/data-flows-annex.md),
  which ships with the software and is pinned by the project. This page does not repeat it.

## Inventory

| Category | What | Store | Purpose | Lawful basis | Retention control | Deleted by | Third parties |
|---|---|---|---|---|---|---|---|
| Account and sign-in | Name, email, role, password hash, MFA data, preferences, per-user LLM budget, login lockout counter | `pg.user`, `pg.organization_membership`, `pg.organization`, `pg.user_setting`, `pg.llm_token_budget`, `redis.lockout` | Provide the account and its access | Operator to fill | life of account | Account erasure, organization erasure | None by default; sign-in providers when configured (annex) |
| Legal acceptance | Which legal document version a user accepted, when | `pg.legal_acceptance` | Evidence that the terms were accepted | Operator to fill | `legal.acceptance_retention_days` | De-attributed on erasure, then removed by the retention task | None |
| Recording files | The uploaded or recorded audio and video, converted copies, thumbnails, partial uploads | `pg.media_file`, `s3.media.file_objects`, `s3.media.multipart`, `s3.media.temp`, `s3.media.live`, `s3.cache.derived`, `fs.temp`, `fs.engine_job_cache`, `mirror.media` | Transcribe and play back the recording | Operator to fill | `files.retention_enabled`, `files.retention_days`, `files.trash_retention_days` | File delete, account or organization erasure; held files are kept (below) | Cloud transcription provider only if configured (annex) |
| Legal hold | Recordings frozen by an administrator | `pg.media_file.legal_hold` | Preserve evidence | Operator to fill | Until the hold is released | Retained on erasure while the hold lasts; erased after release | None |
| Processing state | Task rows, pipeline timings and stage records, live-session state and checkpoints, upload batches, linked media sources, watch sources | `pg.task`, `pg.pipeline_stage_record`, `pg.file_pipeline_timing`, `pg.live_session`, `pg.live_session_checkpoint`, `pg.upload_batch`, `pg.user_media_source`, `pg.watch_source` | Run and show the processing of a recording | Operator to fill | life of account | Deleted with the recording or the account | Source servers you configure for watch sources (annex) |
| Transcripts | Transcript text and timing, per-recording facts, analytics, topic suggestions, search index copies | `pg.transcript_segment`, `pg.file_facts`, `pg.analytics`, `pg.topic_suggestion`, `os.transcripts`, `os.transcript_chunks` | Search, read, export and analyse the recording | Operator to fill | `files.retention_days` (with the recording) | Deleted with the recording or the account | An external LLM provider only if one is configured and used for a feature (annex) |
| Summaries and prompts | Generated summaries, the user's summary prompts, custom vocabulary | `os.transcript_summaries`, `pg.summary_prompt`, `pg.custom_vocabulary` | Summaries and recognition of the user's own terms | Operator to fill | `files.retention_days` (summaries); life of account (prompts, vocabulary) | Deleted with the recording or the account | An external LLM provider only if configured (annex) |
| Speakers and labels | Speaker segments within a recording, names given to them, inferred gender, speaker matches, clusters, identity reviews, speaker collections, and the per-recording voiceprints held in the speaker index | `pg.speaker`, `os.speakers`, `pg.speaker_match`, `pg.speaker_cluster`, `pg.speaker_cluster_member`, `pg.speaker_identity_review.open`, `pg.speaker_collection` | Tell speakers apart, suggest names across recordings | Operator to fill (voiceprints are biometric data in many places) | `privacy.voiceprint_retention_months` | Withdrawal of consent, file opt-out purge, profile delete, recording delete, account erasure | None by default; names sent to an external LLM provider only when configured (annex) |
| Speaker profiles | A named person across recordings: name, averaged voiceprint, consent state, restriction, avatar picture | `pg.speaker_profile`, `s3.media.avatars` | Recognise the same person in many recordings | Operator to fill | `privacy.profile_inactivity_expiry_days`, `privacy.profile_expiry_action` | Profile delete (returns a deletion report), consent withdrawal (voiceprints only), expiry, account erasure | None |
| Consent records | Who recorded a consent, when, purpose, lawful basis, method, the notice version and its hash, evidence reference | `pg.voiceprint_consent_record` | Evidence of the consent and its withdrawal | Operator to fill | `privacy.consent_record_retention_days` | De-attributed when the subject is deleted; deleted after the retention period; never edited | None |
| Data subject request log | Kind, status, dates, outcome and note of each request; the person's message | `pg.data_subject_request` | Show that requests were answered in time | Operator to fill | `privacy.dsr_log_retention_days` | De-attributed on erasure (the message is blanked); deleted after the retention period | None |
| Exports | The archive a person asked for and its job row | `pg.privacy_export`, `s3.media.exports` | Answer an access or portability request | Operator to fill | `privacy.export_retention_hours` | Expiry task, account erasure | None |
| Chat | Conversations, the projects that group them, the sources each answer cited | `pg.chat_conversation`, `pg.chat_project`, `pg.chat_message_source` | Ask questions of the transcripts | Operator to fill | `chat.retention_days` | Conversation delete, retention task, account erasure; cited sources are de-attributed | The configured LLM provider receives the question and excerpts (annex); excerpts are masked for a remote provider |
| Organization of recordings | Tags, collections, comments, hidden-from-me flags | `pg.file_tag`, `pg.collection_member`, `pg.collection`, `pg.tag`, `pg.collection.org`, `pg.tag.org`, `pg.comment`, `pg.user_hidden_media` | Let people organise and discuss recordings | Operator to fill | life of account | Account erasure; organization-wide tags and collections are de-attributed | None |
| Audit trail | Who did what and when (sign-ins, changes, exports, deletions), IP address and user agent | `os.audit` | Security and accountability | Operator to fill | `AUDIT_LOG_RETENTION_DAYS` | Retained through an erasure on purpose; removed by the audit retention task | Your log or SIEM destination if configured (annex) |
| Erasure ledger | That an erasure happened and its receipt (counts, no content) | `pg.erasure_ledger` | Prove an erasure was done and complete | Operator to fill | life of account (ledger entries are kept) | Not deleted by an erasure | None |
| Unclassified index data | Any search-index document the erasure engine could not match to a known index | `os.unclassified` | None (a safety net: finding one blocks the receipt) | Not applicable | Not applicable | Erasure | None |
| Backups | Database dumps taken by the operator | `backup.pg_dumps` | Recovery | Operator to fill | Your backup rotation | Not edited; they leave as they rotate out. A restore re-applies erasures | The location you store backups in |

## Notes

- **Voiceprints are not exported.** An export describes a voiceprint (which profile, how many,
  which model, when) but never hands out the vector: it is derived by the software, not provided
  by the person, and a copy would enable misuse.
- **Inferred gender** is stored with the speaker. It is on by default
  (`privacy.gender_inference_enabled`), is left out of text sent to an external AI provider, and
  the EU-strict [preset](./presets.md) turns it off.
- **Why some rows survive an erasure.** The erasure receipt marks each store `deleted`,
  `de_attributed` (the row stays without the person) or `retained` (with a reason: legal hold,
  audit trail, compliance record, backup rotation). See
  [GDPR erasure and receipts](../operations/gdpr-erasure.md).
- The software trains no model on customer recordings or voiceprints.
