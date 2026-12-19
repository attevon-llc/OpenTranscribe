---
title: "Upgrading to 0.7.0: API, erasure and legal-hold changes"
description: "Upgrading to 0.7.0: API, erasure and legal-hold changes"
---

Part of [Upgrading to 0.7.0](./upgrading-to-0-7-0.md).

## Check this if you script against the API

### Invitation and email-verification errors

**Check this if...** a script or client calls `POST /api/auth/invitations/lookup`,
`POST /api/auth/invitations/accept` or `POST /api/auth/verify-email`.

A bad, expired, revoked or used token still answers `400`, but `detail` is now an object,
`{"code": "...", "message": "..."}`, not a string. The codes are `invitation_invalid` (invitation
routes) and `verification_link_invalid` (verify-email); `message` is the same English sentence as
before, and every bad-token state still gets one identical answer. Read `detail.message`, or
translate from `detail.code` as the web app does. A password-policy refusal on accept is still a
plain string.

### File analytics can be null for a moment

**Check this if...** a script reads `analytics` from `GET /api/files/{uuid}` or
`GET /api/files/{uuid}/analytics` right after a speaker change.

These routes no longer compute a missing analytics row while answering. They queue the
`analytics.analyze_transcript` task (debounced per file) and answer `analytics: null` until it has
stored the row; `PUT /api/transcripts/segments/{uuid}/speaker` no longer recomputes analytics
inline either. A client should treat `null` as "not ready yet" and read again.

### Request bodies are limited

**Check this if...** an API client posts large JSON bodies.

Every route except the file-upload routes now refuses a request body over `MAX_REQUEST_BODY_BYTES`
(default 1 MiB) with `413`. Upload routes keep their own, larger ceilings. Raise the variable in
`.env` only if a legitimate client needs it.

### Adding a tag that is already on the file

Manual adds, bulk tag actions and auto-labelling share one attach step; when two requests race, the
second reports that the file already carries the tag instead of failing.

### Speaker list API is paged

`GET /api/speakers` without `file_uuid` (an account's whole speaker list) now returns at most
1,000 speakers per call, ordered by speaker number. Pass `skip` and `limit` (up to 5,000) to read
further pages. Before 0.7.0 it returned every speaker in one response, which took minutes on
large libraries. Calls with `file_uuid`, and the `for_filter` picker, are unchanged.

### Outages now answer with an error, not an empty result

**Check this if...** a script or monitor reads status codes from the API.

0.7.0 stops reading a dependency outage as "nothing there". Each case below used to succeed or
come back empty; it now fails visibly and can be retried.

| Situation | Answer |
|---|---|
| The database has no free connection, a statement runs too long, or a request exceeds its deadline | `503` with `Retry-After` and `{"code": "server_busy"}`; at sign-in too, never `401` |
| A stored secret cannot be decrypted (`ENCRYPTION_KEY` was changed or is wrong, or the stored value is damaged) | `409` with code `stored_value_unreadable`. Re-enter the credential in its settings page. Nothing connects without credentials or overwrites the stored value |
| Revealing redacted content (transcript view, subtitles, transcript and document export) when its `transcript.view_unredacted` audit record cannot be written | `503`; the content is not shown |
| `POST /api/files/complete` when the uploaded file's header cannot be read for the content check | `503` with `Retry-After`; the upload row is kept, so retry the call. The file is not accepted unchecked |
| `GET /api/admin/timing/{task_id}` while Redis is down | `503` (was `404` "no timing data") |
| ASR local-model restart while the task broker is unreachable | `503` `worker_broker_unavailable` (was `409`) |
| `POST /embedding-migration/start` when the migration lock cannot be read | `503`; an unreadable lock counts as held, so a second migration never starts |
| An OpenSearch outage reached a speaker, voiceprint, cluster or index lookup | `503` with a fixed message (it never quotes the cluster's error text); was `500` |
| An LDAP sign-in when the directory cannot answer (unreachable, timed out, service-account bind or StartTLS refused, unusable CA file or search filter) | `503` with `Retry-After`, audited as `DIRECTORY_UNAVAILABLE`. It does not count toward lockout. A wrong password, a missing user or required group stays `401` and counts. During the outage every sign-in that did not succeed answers the same `503`, including a local account's wrong password, so the answer never reveals whether an account exists; that wrong local password still counts toward the account's lockout, and a correct one still signs in. A monitor that expected `401` during a directory outage will now see `503`. Accounts that may sign in with a local password keep that fallback |
| A sign-in through OpenID Connect whose ID token has no `sub` claim | Refused as an invalid token (the claim is now required); was an internal error |
| A Microsoft 365 email source whose token request is refused | Reported as a failed send or connection test; was an unhandled error |

The three migration `stop` endpoints add `"warnings": ["batch_task_revocation_failed"]` to a `stopped`
answer when in-flight batch tasks could not be revoked, and the embedding-migration status adds
`stalled_check_failed: true`. The web app retries a `503` read with `Retry-After` once and never signs
the user out for a `503`; writes are never replayed. `GET /api/admin/engine-settings/metrics` answers
`{"metrics_collected": false, "workers": {}}`; live worker metrics are the Prometheus endpoints
([Monitoring](./monitoring.md)).

### Organization erasures are scheduled, not immediate

**Check this if...** you run organizations and call `POST /api/org-admin/gdpr/erase-user/{uuid}`
or `POST /api/org-admin/gdpr/erase-organization` from a script.

Both routes used to erase at once and answer `200` with the erasure summary. In 0.7.0 they
answer `202` with a request receipt and the erasure runs 72 hours later (24 to 168, set by a
super_admin), unless an organization admin cancels it with
`POST /api/org-admin/gdpr/erasures/{ledger_uuid}/cancel`. The request now needs the admin's
password or authenticator code in the body (`{"password": "..."}` or `{"mfa_code": "..."}`) and
is refused under a support access grant. Read the result later from the erasure receipt. The
super_admin erasure routes are unchanged.

Before downgrading past this release, cancel any open organization or member erasure (migration
`v464`); the downgrade refuses otherwise.

#### Removing a member now waits before erasing their personal files

`DELETE /api/users/{uuid}` and `DELETE /api/admin/users/{uuid}` still hand an organization's
content to an administrator first. For an account that belongs to an organization they now switch
the account off and schedule the erase of its personal files `gdpr.removed_member_grace_days` later
(default 14, 0 to 21) instead of erasing at once; the answer is still `204` (admin route: `200` with
`scheduled_for`). Restore the account in that window under Settings, Privacy & Redaction, Removed
members. Set the setting to 0 to keep the old immediate erase. Accounts in no organization, which is
every community-edition account, are unchanged.

### Deleting a file now moves it to the trash

**Check this if...** you delete files through the API or a script, rely on a delete freeing
storage straight away, or use `DELETE /api/files/{uuid}/force`.

Before 0.7.0 a delete destroyed the file at once. Now every delete a person makes moves the file to
the trash: it disappears from every view straight away, but nothing is destroyed until its time in the
trash ends (30 days by default; **Settings -> Data & Storage -> File Retention**, 1 to 90 days, applied
to files deleted from then on). The **Trash** page lists, restores and deletes forever; see
[Trash](../user-guide/trash.md).

What changes for API clients and scripts:

- `DELETE /api/files/{uuid}` keeps its route and its `204` answer, but now moves the file to the
  trash. Storage is freed when the file is destroyed, not when it is deleted. A file whose
  processing is still running is no longer refused with `409 FILE_NOT_SAFE_TO_DELETE`: the
  processing is cancelled and the file goes to the trash; if it is restored it comes back as
  cancelled, and reprocessing it finishes the job.
- `DELETE /api/files/{uuid}/force` (administrators) also moves the file to the trash; it no
  longer destroys anything.
- The bulk action `delete` moves each file to the trash. Its `force` field is no longer used.
- To destroy a file now, delete it and then call `DELETE /api/files/{uuid}/purge`. It answers
  `202`, and the file is destroyed within moments by a background job. The bulk actions
  `restore` and `purge` and the routes below do the same for many files.
- New: `GET /api/files/trash` (list), `POST /api/files/{uuid}/restore`,
  `DELETE /api/files/{uuid}/purge` and `POST /api/files/trash/empty`.
- An upload you cancel while it is still uploading is destroyed at once, as before.

Who may do what: the file's owner may move it to the trash, restore it and destroy it. In an
organization, the owner and the organization's administrators may move it to the trash and
restore it, but only an organization administrator may destroy it, so a member's mistake stays
recoverable. A shared file cannot be deleted, restored or destroyed by the people it is shared
with.

Legal holds and takedowns come first. A file under a legal or organization hold cannot be moved
to the trash. A file placed under a hold while it is in the trash stays there, can still be
restored, and is never destroyed while the hold lasts; once the hold is released it is destroyed
on the next hourly check if its time is up. A file under takedown review is never destroyed from
the trash either.

What does not change: retention (**Settings -> Data & Storage -> File Retention**) still deletes
expired files permanently, skipping files already in the trash, and a GDPR erasure or account deletion
destroys the person's files at once, including trashed ones.

Trashed files keep their storage until they are destroyed. The administrator dashboard's file
statistics now show how many files are in the trash and how much space they use
(`trashed_files`, `trashed_bytes`).

### A legal hold now freezes the file's content

**Check this if...** you edit files through the API or a script, or anyone edits recordings that
an administrator has placed under a legal hold (an organization hold, or the hold that comes with
a takedown).

Before 0.7.0 a hold blocked deleting and reprocessing, but transcript, speakers, title and tags could
still be edited, overwriting the only copy. From 0.7.0 every change to a held file's content is refused
with `409` and `detail.error = "FILE_UNDER_LEGAL_HOLD"`, and each refusal is audited as
`content.hold.refused`. `content.transcript.edit` is no longer written; earlier rows keep their label.

For what a hold means for users and administrators, see [Legal holds](../user-guide/legal-holds.md).

Refused with `409`: transcript segment and speaker edits, creating, editing, merging, verifying and
gender-confirming speakers, `PUT /api/files/{uuid}` (every field), AI features (summarize, retry-summary,
identify-speakers, extract, apply, suggestions, auto-label), tag and collection membership changes,
comment edits and deletes, and recovery or retry (`POST /api/files/{uuid}/recover`,
`POST /api/tasks/retry/{uuid}`, `POST /api/my-files/{uuid}/retry`). `POST /api/files/batch-extract`
skips held files (its answer gains `held_skipped`) and answers 409 only when every file is held; the
bulk action answers `200` with `error: "FILE_UNDER_LEGAL_HOLD"` on a held file's row. A plain tag
rename still works.

Operations that span many files leave a held file's speaker as it was instead of refusing (renaming
a speaker profile, confirming a profile's gender, and the speaker-cluster batch operations); their
answers gain `held_skipped`.

Background work skips a held file once its first processing run has finished: automatic summary,
topic extraction, auto-labelling, LLM speaker identification, gender detection, voice matching from
another file, a redaction rescan and the admin redaction reindex. A file held while it is still
being processed finishes that run, and its first redaction scan still runs, so a held file stays
readable where masking is required.

Still allowed on a held file: reading, searching, playing, exporting and downloading it, rebuilding
its search index and other derived copies, and adding a new comment, which is recorded as the new
`content.hold.annotation` event. `content.transcript.edit` is no longer written; earlier rows stay
in the audit log and keep their label.

An account cannot be deleted (`DELETE /api/admin/users/{uuid}`, `DELETE /api/users/{uuid}`, a SCIM
delete) while it has commented on someone else's held file: the answer is the existing
`409 FILE_UNDER_LEGAL_HOLD`, with a new `commented_files_under_legal_hold` count. A GDPR erasure of
such an account keeps those comments and the account row, and finishes once the hold is released,
as it already did for the account's own held files.

**What to do:** a script that changes a held file must have an administrator release the hold
first. Handle `409` with `FILE_UNDER_LEGAL_HOLD` as "this file is preserved", not as a transient
error to retry.
