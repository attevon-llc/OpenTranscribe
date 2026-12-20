---
title: Data subject requests
description: How OpenTranscribe handles access, export, erasure, rectification, restriction and objection requests in the app, the deadlines, the request log and the routes
---

OpenTranscribe has a request log. Every request a person makes about their data, and every one an
administrator records for them (a letter, an email, a phone call), gets a deadline, moves through
fixed statuses and is closed with an outcome. This page says what the software does for each kind
and what stays a human decision.

:::note
Template material, not legal advice; counsel to review. The hosted EU offer (EU region, EU
representative, transfer mechanisms) is out of scope of the open-source core. Whether a request is
valid, whether an exemption applies and whether the identity of the requester is established are
decisions for the operator; the software records them, it does not make them.
:::

## The five kinds, and what each does here

The log has six `kind` values: `access`, `export`, `erasure`, `rectification`, `restriction`,
`objection`. `access` and `export` are handled the same way (the Art. 15 and Art. 20 rights share
one archive).

| Request | Self-service | What the software does | What stays with the operator |
|---|---|---|---|
| Access / export (GDPR Art. 15, 20; CCPA right to know) | Settings, System, "Privacy & data rights", tab "My data": request the export | Builds a JSON archive of the account (recordings' metadata, transcripts, summaries, speaker labels, profile metadata, consent records) or of one speaker profile. The person downloads it with a short-lived link until it expires (`privacy.export_retention_hours`). Raw voiceprint vectors are described, never handed out | Confirming identity when an administrator records the request for someone else |
| Erasure (Art. 17; CCPA deletion) | "My data": the account erasure card, when self-service erasure is on | The existing erasure engine removes the data from every store and writes a receipt ([GDPR erasure and receipts](../operations/gdpr-erasure.md)). In the log the request links to the ledger entry | Self-service erasure is off by default (`gdpr.self_erasure_enabled`); with it off the request waits for an administrator. Legal holds defer erasure |
| Rectification (Art. 16) | Logged as a request | Nothing automatic. People correct speaker names, profile data and transcripts with the normal editing screens; the administrator links the answer and closes the request | Deciding what to correct |
| Restriction (Art. 18) | A speaker profile can be restricted from the profile screen; a person can switch their own voice identification off in their privacy settings | A restricted profile is kept but is not matched against new recordings and is not updated. Switching voice identification off for an account stops new voiceprints without deleting old ones | Restricting other processing of a recording (the software has no per-recording freeze; the legal hold freezes deletion only) |
| Objection (Art. 21) | Logged as a request | The matching controls: a recording can be declined for voice identification, a person can switch it off, a profile's consent can be withdrawn (which deletes its voiceprints) | Weighing a legitimate-interests objection |

**What an erasure reaches in chat.** Chat answers are derived from the recordings they drew on, so
an erasure treats them as derived data. For every erased recording, in the same transaction as the
file row: each answer that used it (cited or only offered to the model) is emptied together with
its reasoning, and its diagnostics are cut to counts and timings (the speaker names it resolved,
its rewritten query and its plan go); an answer that only replayed such an answer as history is
emptied too, because every reply is linked to the recordings of the answers it replayed. Answers
written before that was recorded are linked once by a one-time backfill that runs at the first
start after the upgrade, and it is deliberately broader than the live rule: it links every later
answer of a conversation to the recordings of ALL earlier answers there, and it withdraws every
later answer of a conversation that already holds an erased answer, whether or not that answer was
replayed. It errs toward removing too much, never too little; the recording is removed from the pinned
recordings of every conversation and project that named it, and a scope left with nothing is marked
withdrawn so chat refuses it instead of searching everything; the cached search results are
invalidated. This applies to other users' conversations as well, because a shared recording is
quoted in their history. The person's own questions stay. A takedown hides the same answers
reversibly (in the list, in the model's history and in the subject-access export) without rewriting
them. Removing a recording after its takedown was upheld takes the chat content exactly as an
erasure does. An ordinary delete, trash, a purge from the trash, or retention changes none of it: the answer
stays, marked as based on a deleted recording. The written policy is in
[chat after a recording is deleted](../features/rag-chat.md#when-a-recording-is-deleted).

Withdrawing consent for a speaker profile is not a request kind. It is an action with the same
screen as granting, and it deletes the profile's voiceprints. See the
[user guide](./user-guide.md#speaker-profiles).

## Deadlines

- The clock starts when the request is **received**. The default is **30 days**
  (`privacy.dsr_response_days`, allowed 7 to 90). The [US-biometric preset](./presets.md) sets 45
  (CCPA response time); the EU-strict preset keeps 30 (one month, Art. 12(3)).
- A request recorded after the fact may carry its real received date, up to 365 days back, so the
  deadline counts from the date it arrived.
- **One extension**, with a written reason, up to **60 days** beyond the original deadline. A
  second extension is refused (`already_extended`). Art. 12(3) allows two further months for
  complex or numerous requests; the person must be told within the first deadline. The software
  stores the reason; telling the person is yours.
- An open request past its effective deadline shows as overdue, first in the administrator's
  list. Overdue is a view, not a notification: nobody is emailed.

## Statuses and outcomes

```text
received -> in_progress -> completed | rejected
received | in_progress  -> rejected          (refused at once)
received | in_progress  -> cancelled         (the person withdrew it)
```

| Closing status | Allowed outcomes |
|---|---|
| `completed` | `fulfilled`, `partially_fulfilled`, `no_data` |
| `rejected` | `refused_identity`, `refused_exemption` (a note saying why is required) |
| `cancelled` (by the person) | `withdrawn_by_subject` |

Two people acting at once cannot both win: a move is one conditional update, and the second gets
`409 not_open`. A closed request cannot be reopened; record a new one.

## Linking

An open request can be linked to the object that answers it, so the log shows the evidence:

- the **export** (`export_uuid`),
- the **erasure ledger entry** (`erasure_ledger_uuid`),
- a **consent record** (`consent_record_uuid`), for example the withdrawal that answered an objection.

Each object must belong to the request's subject. An unknown identifier and someone else's answer
the same `link_mismatch`, so a link cannot be used to probe for other people's objects. A
self-service access/export request links its own export; a self-service erasure links its ledger
entry and moves to `in_progress`.

## What is logged

- The request itself: kind, status, channel (`self_service` or `admin_recorded`), dates, deadline,
  extension and its reason, handler, outcome, response note, links. The person's message is stored
  (up to 2000 characters).
- Audit events (identifiers and codes only, never names or the message text):
  `privacy.dsr.received`, `privacy.dsr.status_change`, `privacy.export.requested`,
  `privacy.export.completed`, `privacy.export.downloaded`. An event is stamped with the
  organization when the request belongs to one, so it appears in that organization's audit log.
- When the person's account is erased, the log keeps that a request was handled but blanks the
  message and the subject reference. Closed requests are deleted after
  `privacy.dsr_log_retention_days` (0 keeps them).

## Routes

Everything is under `/api`. Lists are cursor-paged (`cursor`, `limit` 1 to 100).

| Who | Route | Purpose |
|---|---|---|
| Any user | `POST /privacy/me/exports`, `GET /privacy/me/exports`, `GET /privacy/me/exports/{uuid}`, `POST /privacy/me/exports/{uuid}/download` | Own exports (409 `export_disabled` when `privacy.export_self_service_enabled` is off) |
| Any user | `POST /privacy/me/requests`, `GET /privacy/me/requests`, `POST /privacy/me/requests/{uuid}/cancel` | Own requests; someone else's is a 404 |
| Super admin | `GET`/`POST /admin/privacy/requests`, `GET`/`PATCH /admin/privacy/requests/{uuid}`, `POST /admin/privacy/exports` | The whole log; record a request; extend, link, move; export for a person |
| Organization admin | The same under `/org-admin/privacy/requests` and `/org-admin/privacy/exports` | Scoped to the organization (needs the `org.defaults` capability; refused under a support-access grant). The export covers only rows stamped with that organization |

Admin PATCH applies, in this order and in one transaction: extension, links, then the status move.
A refusal part-way leaves nothing changed.

## A practical sequence for an administrator

1. Open the "Requests" tab. Overdue requests are first.
2. For a request that arrived outside the app, use "Record a request" and enter the date it arrived.
3. Confirm identity outside the app. If it cannot be confirmed, close as `rejected` with outcome
   `refused_identity` and a note.
4. Do the work (export, erasure, correction), link the result, then close with an outcome.
5. If you need more time, extend once, with the reason, and tell the person before the original
   deadline.
