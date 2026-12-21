# Abuse, DMCA & Safe-Harbor Takedown Policy

OpenTranscribe lets users ingest media from arbitrary URLs (yt-dlp, 1800+
platforms) and upload arbitrary files. Any service that accepts third-party
content needs a published intake address and a working takedown path to qualify
for safe-harbor protection (DMCA §512 in the US, the e-Commerce Directive /
DSA in the EU, and equivalents elsewhere). This document describes the intake,
the Acceptable Use Policy summary, the repeat-infringer policy, the response
SLA, and the technical enforcement mechanism.

> **Self-host operators:** this is a template. You are the service operator for
> your deployment — set `ABUSE_CONTACT_EMAIL`, publish your own contact address,
> and adapt the SLAs/jurisdiction to your situation. The technical enforcement
> (admin quarantine/takedown) ships in the product; the policy text is yours.

## Intake — `abuse@`

Reports of abuse, copyright infringement (DMCA notices), and other illegal or
policy-violating content go to the **abuse contact address**, configured via the
`ABUSE_CONTACT_EMAIL` environment variable (surfaced in the UI/API; empty = not
configured). A typical convention is `abuse@<your-domain>`.

A valid **DMCA takedown notice** should include:

1. A physical or electronic signature of the copyright owner (or authorized agent).
2. Identification of the copyrighted work claimed to be infringed.
3. Identification of the material to be removed and information reasonably
   sufficient to locate it (the OpenTranscribe **file UUID** or share URL is
   ideal).
4. The complainant's contact information (address, phone, email).
5. A good-faith statement that the use is not authorized.
6. A statement, under penalty of perjury, that the information is accurate and
   the complainant is authorized to act.

**Counter-notices** (from the uploader, disputing a takedown) should reference
the same file UUID and include the uploader's contact information and a
good-faith statement. Uploaders learn of a takedown through an **in-app
notification** (see [Owner notice](#owner-notice-dmca-512g) below) that carries
the takedown reason, the file UUID to reference, and the abuse-contact address
to send the counter-notice to. Counter-notices are handled out-of-band by the
operator; once resolved, an admin restores the file via the release endpoint
and the uploader is notified that access is restored.

## Acceptable Use Policy (AUP) summary

Users may **not** upload, ingest, or process content that:

- Infringes a third party's copyright, trademark, or other IP rights.
- Is unlawful, defamatory, or violates another person's privacy or publicity
  rights (including non-consensual intimate imagery or unlawful surveillance
  recordings).
- Contains CSAM or any content that sexually exploits minors — this is reported
  to the relevant authorities and the account is terminated immediately.
- Promotes terrorism, violence, or illegal activity.
- They do not have the lawful right to record, store, transcribe, or share.

> **Note:** content **redaction** (PII / profanity / toxicity masking) masks
> *displayed text* — it is a read-time transform, **not** a takedown. Removing
> content from public availability is the **quarantine/takedown** mechanism
> below.

## Repeat-infringer policy

Per DMCA §512(i), the service terminates the accounts of **repeat infringers**
in appropriate circumstances:

- Each substantiated takedown is recorded against the uploading account (the
  takedown action is written to the audit log, keyed by `quarantined_by` and the
  file's owner).
- An account that accrues **three (3) substantiated infringement strikes**
  within a rolling 12-month window is subject to suspension or termination, at
  the operator's discretion.
- Strikes are removed if the corresponding takedown is reversed (e.g. a
  successful counter-notice or a withdrawn complaint).

## Response SLA

| Action | Target |
| --- | --- |
| Acknowledge receipt of a complete abuse/DMCA notice | **48 hours** |
| Quarantine clearly-infringing or illegal content once identified | **promptly**, typically within 24 hours of triage |
| Forward a valid counter-notice to the complainant | **48 hours** |
| Restore content after a valid counter-notice (absent a court action) | **10–14 business days** (per DMCA §512(g)) |

CSAM and imminent-harm reports are handled immediately, outside the standard
queue.

## Technical enforcement — admin quarantine / takedown

The enforcement mechanism is a per-file **quarantine** (takedown) on
`MediaFile`, independent of the processing status, so even a fully-transcribed
file can be taken down and later restored to exactly its prior state.

**State** (added in migration `v370_add_media_file_quarantine`):

- `is_quarantined` — the authoritative takedown flag (default `false`).
- `quarantine_reason` — free-text reason (DMCA notice ref, AUP clause, report id).
- `quarantined_at` / `quarantined_by` — when, and which admin applied it.
- `legal_hold` — source-of-truth flag that the object must not be deleted while a
  dispute/notice is open. Mirrored best-effort onto the stored object as an
  object **legal-hold** (requires object-lock on the bucket; degrades gracefully
  when unavailable, e.g. the dev stack's store).

**Effect:** a quarantined file is **excluded from every read surface** for
non-admins — gallery list, file detail, search results/snippets, streaming,
download, and thumbnail all return *not found* (404). The original media and
transcript are **never deleted** by a takedown — hiding is a read-time transform,
so the row survives for the audit and appeal trail. Admins retain visibility to
review and release. An export already in flight is re-checked when the worker
runs and again after its upload, and a finished export or download render that
holds the file is deleted from the cache bucket by the takedown itself (see
[Presigned URL revocation](#presigned-url-revocation-issue-907-fixed)); a copy
that cannot be deleted is reported as an incomplete revocation. Enforced by `takedown_service.exclude_quarantined` (list/search
pre-filters) and `takedown_service.is_hidden_for`, applied centrally in
`services/uuid_helpers.get_file_by_uuid_with_permission` and explicitly on the
thumbnail route; pinned by `backend/tests/api/test_takedown_quarantine.py` and the
`*_quarantine.py` suites under `backend/tests/api/`.

### Owner notice (DMCA §512(g))

Because the quarantined file 404s for its owner on every surface, the owner is
told about the takedown through a **persistent in-app notification** (WebSocket
event `file_takedown`, kept in the notification panel) sent when the file is
quarantined. The notice contains:

- **which file** was taken down (media title, falling back to the filename) and
  its **file UUID** (to reference in a counter-notice);
- the **admin-recorded takedown reason** (`quarantine_reason` — the DMCA notice
  ref / AUP clause the admin entered);
- **counter-notice instructions** pointing at the deployment's
  `ABUSE_CONTACT_EMAIL`; when that variable is unset, the notice directs the
  owner to contact the service operator.

The identity of the acting admin is **never disclosed** to the owner, and the
file itself **stays hidden** (the 404 gate above is unchanged) — the
notification is the owner's §512(g) surface. When an admin releases the file
(e.g. after a successful counter-notice), the owner receives a second
notification (`file_takedown_released`) that access is restored, with a link to
the file. Notification delivery is best-effort: a delivery failure is logged
and **never blocks the takedown or the release**.

**Admin endpoints** (admin / super-admin; every action is audit-logged):

| Method & path | Purpose |
| --- | --- |
| `GET  /api/admin/files/quarantined` | List taken-down files for review (newest first). |
| `POST /api/admin/files/{uuid}/quarantine` | Take a file down. `reason` is what the owner is shown; **exactly one** of `notice_uuid` (a recorded notice) or `operator_action_reason` (the explicit "no notice" reason) is required; optional `legal_hold`. |
| `POST /api/admin/files/{uuid}/release` | Release a file (restore access, optional clear legal-hold, optional `reason`, kept on the notice record as the outcome note). |
| `POST /api/admin/files/{uuid}/remove` | Destroy a file whose takedown was upheld, and the chat content derived from it (see [Removal under an upheld takedown](#removal-under-an-upheld-takedown-issue-1213)). Irreversible. Optional `reason`. |

Audit event types: `admin.file.quarantine`, `admin.file.release`, `admin.file.remove` (in the FedRAMP
AU-2/AU-3 audit log). Every event records `actor_role` (`platform_admin` or `org_admin`),
`authority` (`platform` or `organization`) and `previous_origin`; a release or a removal also
records the optional `reason`.

The platform routes need **no support-access grant** and accept none: every `/api/admin`
route answers `support_grant_action_not_permitted` to a request carrying a grant header, and
they are deliberately **not** behind a capability, so the operator can always act on a notice.

### Removal under an upheld takedown (issue #1213)

A takedown hides a file and keeps it, so it can be reversed. When a notice is **upheld** the file
has to go: notice-and-action systems (DMCA 17 U.S.C. 512, the EU DSA Articles 16 and 17) end an
upheld notice with removal, and a platform that keeps upheld material hidden but stored keeps the
liability and the data. `POST /api/admin/files/{uuid}/remove` is that end.

What it needs, checked under the file's row lock before anything is written:

- the file is quarantined and at least one of its notice records is `upheld` (otherwise 409
  `takedown_removal_not_upheld`; an open or contested notice, a released takedown and a file never
  taken down are all refused);
- the actor's authority covers the takedown: the operator removes any, an organization only its
  own tenant's takedown and never the operator's ("platform wins", 403 `takedown_platform_origin`);
  there is no organization route for it yet;
- no hold other than the takedown's own covers the file. An organization's hold, the operator's
  own `content_hold`, or a `legal_hold` flag the takedown did not place (one kept on purpose by
  `release` with `clear_legal_hold=false`; an organization never owns the flag) refuses the removal
  (409 `FILE_UNDER_LEGAL_HOLD`), because a hold exists to keep the file; release that hold first.
  Nothing is changed by a refusal.

What it does: lifts the takedown's own hold (the `legal_hold` flag and the storage object lock),
destroys the file through the one canonical purge with the legal tier, and in the purge's own
row-delete transaction closes every notice record of the file that is in force at that moment as
`removed` and stages the audit event. The destroy and the record of it therefore commit together or
not at all. A failure before any store is touched answers 500 `takedown_removal_failed` and changes
nothing. A failure after the stores were destroyed (a record that cannot be written, for example)
rolls the row delete back with its record, so the file, its answers and its links stay, but the
copies are gone: it answers 200 with `removed: false` and `stopped_because: error`, audited `partial`,
and a retry finishes the removal. Either way the takedown's hold is put back, and a retry after a
crash that left the flag lifted restores it too (the record that the takedown placed a hold is the
link's `legal_hold_placed`). The upheld decision's own `outcome_at` and `outcome_note` are kept;
`removed_at` is the removal, and an undecided record gets the removal time as its outcome time. The
notice records outlive the file (they name it by its snapshot uuid), and the event is audited as
`admin.file.remove` with the link uuids and counts, never the file's name or content.

The stores are destroyed with no transaction open, so something can change meanwhile. The purge
rechecks, under the row lock and before the row delete, that the file is still quarantined with an
`upheld` record and still unheld by anyone else. If a release landed, or another hold, the row is kept
and the answer is 200 with `removed: false` and `stopped_because` (`takedown_changed`, `legal_hold` or `error`):
the copies are already destroyed, which the answer and an audit event with outcome `partial` say, the
takedown's hold is put back only when the takedown still stands, and a release's outcome is never
undone or rewritten as a removal. A `release` that keeps the hold (`clear_legal_hold=false`) and lands
meanwhile still ends with the hold on, even though the removal had lifted the flag a moment before. A notice recorded during the destroy is closed with the rest. If a
copy in object storage or the search index survives a destroy that finished, the answer has
`complete: false` and the audit outcome is `partial` (a residual found only after the commit, in the
last refresh of the speaker aggregates, is a second `partial` event, because the first is already final); the file row is gone either way. On a bucket with
object lock the object may outlive the row for that reason and need manual cleanup (the
`residual_errors` count says how many copies).

A file another path destroyed first (an erasure, a purge) is a 404: nothing is left to remove, and a
removal must not claim a destroy it did not make. That path has its own record, and the takedown's
record stays `upheld` with its file gone.

**Chat content.** The file's derived chat content goes with it, in the same transaction as the file
row: every answer that drew on the file is emptied with its reasoning, and its stored diagnostics
(`msg_metadata`) are cut to the allow-listed count, id and code keys of `metadata_policy` (the speaker
names it resolved, its rewritten query and its plan go), the file is removed from every conversation and project scope that named it (a scope left
with nothing is refused, never widened), and the retrieval cache is invalidated. This is the same
legal tier as a GDPR erasure. It is the only takedown path that does so: releasing a takedown and
then deleting the file is an ordinary delete, which keeps the chat answers and marks them as based on
a deleted recording. The written policy is the "When a recording is deleted" section of the chat
feature page (`docs-site/docs/features/rag-chat.md`).

Like every `/api/admin` route it refuses a request carrying a support-access grant: a grant never
destroys tenant data.

### Takedown notice records (issue #1254)

The quarantine flags on the file row are wiped by a release, and the audit trail is a log that is
kept until an operator removes it (nothing is purged automatically: `AUDIT_LOG_RETENTION_DAYS`
defaults to `0`, keep forever, and when an operator sets it the daily sweep only prunes the two
audit tables (`auth_config_audit`, `support_access_use`), never takedown records). Neither answers "which notice did we receive
three years ago, about which file, and what became of it" once the file is purged. The notice
records do. They live in Postgres and are written **in the same transaction** as the quarantine
flags, so a quarantined file with no record cannot exist.

- `takedown_notice`: one row per legal notice, or per operator action that had none. Type
  (`dmca`, `court_order`, `abuse_report`, `aup`, `other`, `operator_action`), when it was
  received, an opaque `requester_reference`, the internal `basis`, and who recorded it.
- `takedown_notice_file`: one row per file a notice covers, with **that file's** outcome:
  `open`, `counter_notice`, `upheld` or `released`. One letter can end differently for each file,
  so a notice's own status is derived (`open` while any file is open or contested, else
  `resolved`), never stored. `released` is set only by the release action, never by a PATCH, so
  the record cannot say a file was restored while it is still hidden.
- `takedown_notification`: who was told, by which channel, with what result. Enums only.

**What is deliberately not stored.** No requester name, address or contact detail: the reference
is a case number or ticket id, and the operator keeps the complainant's details in their own
system. The file, its owner and its organization are kept as snapshot uuids beside
`ON DELETE SET NULL` keys, so a purge, an account deletion or an organization erasure leaves the
record intact with only the live links nulled. The reason the owner was shown is copied onto the
record at quarantine time, because a release wipes the live column. **Retention:** records are
kept indefinitely; there is no purge task and no setting.

**Every takedown names its basis.** The quarantine request cites a recorded notice or states an
operator action; sending neither, or both, is a 422, and an unknown notice is a 404. An
organization administrator has no notice to cite: their stated reason is recorded as an
`operator_action` notice with organization authority. A notice that was closed for a file cannot
be reused for it (409); record a new one.

| Method & path (admin) | Purpose |
| --- | --- |
| `POST /api/admin/takedown-notices` | Record a notice. Changes no file. |
| `GET  /api/admin/takedown-notices` | List, newest received first. Filters: `status` (`open`/`resolved`), `notice_type`, `from`, `to`, `organization_uuid`, `file_uuid`. |
| `GET  /api/admin/takedown-notices/{uuid}` | One notice with its files. |
| `PATCH /api/admin/takedown-notices/{uuid}/files/{file_uuid}` | Record `counter_notice` or `upheld`. The file stays hidden; 409 once released or when the file is not under takedown. |
| `POST /api/admin/takedown-notices/{uuid}/notify` | Email each affected owner once for the notice (`event`: `quarantined` or `released`). |
| `GET  /api/admin/takedown-notices/export` | CSV or JSON, one row per covered file. |

**Export.** `format=csv|json`, optional `from`/`to` on the received date, capped at
`TAKEDOWN_EXPORT_MAX_ROWS` rows (a partial export says so in `X-Export-Truncated`). Every CSV cell
is spreadsheet-formula neutralised (`app/utils/csv_safe.py`), the filename is built from the date
alone, and each export is itself audited (`admin.takedown_notice.export`, with the row count). It
does not depend on OpenSearch.

**The owner's view.** `GET /api/takedown-notices/mine` returns the signed-in user's own takedowns:
the file, the notice type, the reason they were shown, the status, and where to send a
counter-notice (the abuse contact, or their organization's administrators for an organization
takedown). The response model has no field for the basis, the requester reference or the handler.
This replaces reliance on the live notification, which is a publish with no server-side copy and
so never reached an owner who had no open session at that moment. Settings shows a "My takedown
notices" section to any user who has at least one.

**Email.** Optional and best effort. Recipients come from the record (the file's owner, if the
account is still active), never from the request. One email per owner per notice and event, however
many files, and a repeat call sends nothing new. It uses the same transport as other transactional
mail (the designated email configuration, else `SMTP_HOST`); with neither, the attempt is recorded
as `skipped_no_transport` and nothing is logged beyond a one-line note. Every value in the message
is HTML-escaped and the body is never written to the log. Organization administrators are not
emailed yet.

**Repeat-infringer strikes** stay a manual decision. The `upheld` and `released` outcomes are the
data a strike count needs; counting them and acting on the count is not automated.

### Organization takedown (issue #1253)

In a deployment that hosts several organizations, a notice can reach an organization's own
administrators. They can take down and release **their own organization's files**, through a
second door onto the same implementation (`takedown_service`):

| Method & path | Purpose |
| --- | --- |
| `GET  /api/org-admin/files/quarantined` | This organization's taken-down files (`include_legal_holds` also lists released files that are still held). |
| `POST /api/org-admin/files/{uuid}/quarantine` | Take one of this organization's files down (`reason`). |
| `POST /api/org-admin/files/{uuid}/release` | Release a file this organization took down (optional audit-only `reason`). |

Gated by `require_org_admin` **and** the server-enforced capability `org.takedown`, which is
off in the community edition (the routes answer 404, also for a superuser). Another
organization's file, a personal file and a missing file all return the same 404, and a probe is
audited in the *caller's* organization with no reference to the file asked about. Organization
administrators exist only through the managed-edition identity mirror, so on a community
deployment this surface is inert.

**Who holds a file is recorded** in `media_file.takedown_origin` (`platform` or
`organization`), and the rule is **platform wins**:

| Action | Platform | Organization administrator |
| --- | --- | --- |
| take down a clean file | allowed (origin `platform`) | allowed (origin `organization`) |
| take down a file an organization holds | allowed, **escalates** to `platform` (the earlier reason is kept in the audit event) | allowed (refreshes the reason) |
| take down a file the platform holds | allowed | refused, `409 takedown_platform_origin`, nothing changed |
| release an organization takedown | allowed | allowed |
| release a platform takedown | allowed | refused, `403 takedown_platform_origin`, nothing changed |

Authority comes from the **route**, not the caller's roles: a person who is both a platform
and an organization administrator acts as the organization on these routes. A held file with
no recorded origin reads as `platform`; a database trigger makes that state unrepresentable.

What an organization administrator sees of a takedown the **operator** placed: the row, with
`can_release: false`, and neither the reason nor the actor (those fields are absent from the
payload). They cannot open a quarantined file; the queue is metadata only.

Differences from the platform path, each deliberate:

- **No legal hold.** The takedown route never places one: an organization that needs to keep
  files from deletion uses an organization hold instead (see
  [Hold, quarantine and organization hold](#hold-quarantine-and-organization-hold-issue-1276)).
- **Owner notice** names "an administrator of your organization" and directs a counter-notice to
  the organization's administrators, never to `ABUSE_CONTACT_EMAIL`; the acting administrator
  is not disclosed.
- **Rate limit** `ORG_TAKEDOWN_RATE_LIMIT` per user (one budget shared by both POSTs): every
  takedown bumps the deployment-wide retrieval-cache version, so one tenant's churn costs every
  tenant their cache until a per-tenant version exists.

### Hold, quarantine and organization hold (issue #1276)

Three different things keep a file from disappearing. Do not mix them up:

| | Quarantine (takedown) | Takedown's legal hold | Operator hold (no takedown) | Organization hold |
|---|---|---|---|---|
| Set by | An operator, or an organization administrator for its own files | The operator, with the takedown | A platform administrator, on files or a whole collection | An organization administrator, on files or a whole collection |
| Stored in | `media_file.is_quarantined` | `media_file.legal_hold` | `content_hold` / `content_hold_file` with `authority = 'platform'` | `content_hold` / `content_hold_file` with `authority = 'organization'` |
| The owner can still see and play the file | No | Yes (when not quarantined) | Yes | Yes |
| Blocks delete, cancel-upload, account deletion, retention, GDPR erasure | Retention only | Yes | Yes | Yes |
| Blocks reprocess and retry | No | Yes | Yes | Yes |
| Transcript edits | Not reachable (the file is hidden) | Refused (a hold freezes the content) | Refused (a hold freezes the content) | Refused (a hold freezes the content) |
| Has a reason, matter reference and history | No | No | Yes | Yes |
| Released by | Whoever holds the takedown | The operator, from the quarantine screen | A platform administrator, in Settings > Legal holds or `POST /api/admin/holds/{uuid}/release` | An administrator of that organization only; staff cannot release it through the product |

`services/hold_guard.py` answers "held by anyone" for the last three, and a scan test fails on any
other reader of the platform flag. A refusal (`409 FILE_UNDER_LEGAL_HOLD`) says whether the
platform, the organization or both hold the file; an organization administrator additionally gets
the hold ids to release. The hold's reason is administrator-only text and appears in no refusal,
audit event or socket message. A collection hold also covers files added to the collection later,
and a held file cannot be removed from the held collection. Releasing the operator's hold does not
lift the storage object lock while an organization hold still covers the file, and erasing an
organization keeps its row (and defers the rest) while one of its holds is active.

## Presigned URL revocation (issue #907, FIXED)

A takedown revokes **access going forward** — the file 404s on every list/detail/stream/
download/search-snippet surface, immediately. Historically it did **not** revoke a presigned
object-store URL that had already been handed out before the takedown: every presigned media URL is
valid for `MEDIA_URL_EXPIRE_SECONDS` (6 hours, default) from the moment it was minted, so a URL
a viewer opened minutes before an admin quarantined the file kept working for the rest of that
window regardless of the takedown. **This is now fixed for the bundled store (Silo, `STORAGE_BACKEND=minio`).**

### The mechanism

Browser-facing GET presigns — `GET /api/files/{uuid}/stream-url` (video/audio/thumbnail,
`backend/app/api/endpoints/files/single_file.py`) and the download/preview equivalents
(`minio_service.get_presigned_download_url`, `MinIOService.get_presigned_url`) — are signed by
a dedicated, **non-root service-account identity** (`backend/app/services/
storage_presign_identity.py`) instead of the root credential. That identity's inline policy
**Denies `s3:GetObject`** on any object carrying the object tag
`STORAGE_QUARANTINE_TAG_KEY=true` (`ot-quarantine`, `backend/app/core/constants.py`), with a
`StringEquals` condition — Silo evaluates the Deny against the object's *current* tags on every
request, not at signing time, so:

- **Quarantining a file tags it** (`takedown_service.quarantine_file` →
  `media_revocation.revoke_media` → `minio_service.write_object_quarantine_tag`, on the primary
  object, the thumbnail and the playback rendition). A URL minted **before** the takedown 403s
  the instant the tag lands — same URL, same signature, no re-mint needed.
- **Copies in the cache bucket are deleted, not tagged.** A download render
  (`derived/{file_id}_...`: extracted audio, burned-in-subtitle video) and every bulk ZIP or
  DOCX/PDF export holding the file (found through `bulk/by-file/{file_id}/` marker objects, written
  before the export is uploaded) are removed by `media_revocation_cache.remove_cache_copies`.
  Deleting them means a release has nothing to restore (they are rebuilt on demand) and needs no
  Deny on the cache bucket. An export or render that finishes during a takedown is re-checked
  after its upload and deleted (`remove_if_quarantined`). A copy that cannot be listed or deleted
  makes the revocation **incomplete** (`reason: copy_removal_failed`). Extracted-audio keys
  written before cache key hardening (`derived/{name}_audio_*`, no file id) are removed by name
  with their file, and swept once at startup.
- **The last committed state wins.** `media_revocation.settle_file` applies the database state,
  re-reads it, and re-applies until the two agree (bounded), so a quarantine and a release that
  race leave storage matching whichever committed last. Every tag write reads the tag set back
  and retries once, so a concurrent writer that replaced the whole set (S3 tag writes are not
  conditional) is detected (`ConcurrentTagWrite`) instead of reported as applied. The storage
  calls run on a bounded client (`TAKEDOWN_STORAGE_TIMEOUT_SECONDS`, no transport retries) with
  no database transaction open, and no new round starts after
  `TAKEDOWN_SETTLE_DEADLINE_SECONDS`; if the database changed again after the last state that
  could be applied, the result is incomplete with reason `state_changed`. A playback
  rendition that finishes during a takedown is tagged by the same path (`settle_object_tag`), and
  an ERROR names a refused write.
- **Releasing a file untags it** (`takedown_service.release_file`), which restores the SAME
  pre-existing URL to 200. Because a still-tagged object also 403s a *brand-new* presigned URL,
  the untag is retried up to 3 times with a short backoff before the release logs an ERROR (not
  a warning) — a failed untag leaves the file released in the database but unplayable until it
  is retried and succeeds.
- The identity is least-privilege by construction: it cannot list the bucket and cannot clear
  the quarantine tag itself (no `s3:ListBucket`/`s3:PutObjectTagging`/`s3:DeleteObjectTagging`
  in its policy) — the identity a Deny is keyed on must not be able to remove its own key.

### Honest limitations

- **Bundled store only.** There is no admin API on native AWS S3 (`STORAGE_BACKEND=s3`): the quarantine
  tag is still written to the object (harmless), but nothing enforces a Deny on it. An operator
  running against real S3 must attach an equivalent bucket policy by hand:

  ```json
  {
    "Version": "2012-10-17",
    "Statement": [
      {
        "Effect": "Deny",
        "Principal": "*",
        "Action": "s3:GetObject",
        "Resource": "arn:aws:s3:::<your-media-bucket>/*",
        "Condition": {
          "StringEquals": { "s3:ExistingObjectTag/ot-quarantine": "true" }
        }
      }
    ]
  }
  ```

  Note this Denies the **whole bucket policy**, including root-signed requests — S3 bucket
  policies (unlike root-signed requests under a Silo service-account Deny) apply regardless of
  which principal signed the request, so this is actually *stronger* than the bundled store's mechanism on
  that one axis, at the cost of needing to be applied by hand rather than shipped automatically.
  It also means the backend itself cannot read a quarantined object until release.

  **The policy only enforces a tag that landed.** The identity OpenTranscribe signs with (the
  IAM role, or the static key under `S3_USE_IAM_ROLE=false`) must also be allowed to read and
  write the tag. Derived from the code (`write_object_quarantine_tag` is a read-modify-write
  because S3 replaces an object's tag set wholesale):

  | Action | Resource | Used by |
  | --- | --- | --- |
  | `s3:GetObjectTagging` | `arn:aws:s3:::<your-media-bucket>/*` | the read half of every tag/untag |
  | `s3:PutObjectTagging` | `arn:aws:s3:::<your-media-bucket>/*` | setting the tag on quarantine AND clearing it on release (the remaining set is written back; `s3:DeleteObjectTagging` is never called) |
  | `s3:GetBucketPolicy` | `arn:aws:s3:::<your-media-bucket>` | the startup posture check and the per-quarantine `enforcement` check |
  | `s3:PutObjectLegalHold` | `arn:aws:s3:::<your-media-bucket>/*` | optional: the best-effort object legal hold, Object Lock buckets only |
  | `s3:ListBucket` | `arn:aws:s3:::<your-cache-bucket>` | finding a file's derived renders and exports |
  | `s3:DeleteObject` | `arn:aws:s3:::<your-cache-bucket>/*` | deleting them on takedown |
  | `s3:PutObject`, `s3:DeleteObject` | `arn:aws:s3:::<your-media-bucket>/_opentranscribe/probes/*` and `arn:aws:s3:::<your-cache-bucket>/_opentranscribe/probes/*` | the startup probe's throwaway object (the app already holds both for media); a refused media-bucket delete is logged as a leftover probe object, not as a missing takedown permission |

  **Full policy.** The table above covers quarantine only. The complete list of S3 actions the
  application uses, with an example policy, is in
  [Object storage: Complete IAM policy reference](../../docs-site/docs/operations/object-storage.md#complete-iam-policy-reference).

  **What counts as enforcing.** The policy is read conservatively: only an unconditional
  `Deny` of `s3:GetObject` (or `s3:Get*`, `s3:*`, `*`) to every principal (`"*"` or
  `{"AWS": "*"}`/`["*"]`) on the whole bucket (`<bucket>/*` or `*`), conditioned on exactly
  `StringEquals s3:ExistingObjectTag/ot-quarantine = true`, verifies. A statement that is
  narrower in any way (an extra condition key or operator, `NotPrincipal`/`NotAction`/
  `NotResource`, a named principal, a prefix resource) reads as `unknown`, so the report says
  `enforcement_unverified` rather than claiming the Deny is in place.

  Without the two tagging actions every takedown on S3 leaves issued URLs working even with the
  Deny attached. That was observed on a staging deployment: before this was reported loudly,
  the refusal was a single WARNING (`AccessDenied`) while the quarantine API answered a clean
  200. With all three actions granted, an issued URL went 206 → 403 on quarantine and back to
  206 on release.

  At startup (`STORAGE_BACKEND=s3`) the backend checks both halves, non-fatally:
  `storage_presign_identity.report_native_s3_revocation_posture` reads the media bucket's
  policy and logs **one WARNING** if this Deny is missing or the policy can't be read (naming
  `s3:GetBucketPolicy` when it was refused), INFO if it is present; and
  `media_revocation_probe.report_native_s3_tagging_posture` writes a probe object with a key
  unique to this boot (`_opentranscribe/probes/<uuid>`, with the `s3:PutObject`/
  `s3:DeleteObject` the app already needs) on the bounded, no-retry probe client, sets and
  clears the quarantine tag on it and deletes it, then does the same list/delete round trip in
  the cache bucket, logging an **ERROR naming each missing action and its bucket**. It never
  blocks startup. Caveats: it proves the permissions under `_opentranscribe/probes/` only, so an
  IAM policy scoped to other prefixes can pass the probe and still refuse a real object; on a
  versioned bucket each boot leaves a delete marker and a noncurrent version under that prefix
  (add a lifecycle rule for it); an Object Lock default retention can make the probe delete
  fail. Set `STORAGE_TAG_PROBE_ENABLED=false` to skip the probe entirely. Without the Deny, the
  mitigation is the presigned-URL TTL: an already-minted URL for a quarantined file stays valid
  for up to `MEDIA_URL_EXPIRE_SECONDS` (6 h default, capped by `PRESIGNED_URL_MAX_SECONDS`) —
  lower it to shorten that window, at the cost of long recordings needing a fresh URL
  mid-playback. Presigning itself logs nothing on S3; the old per-process "ROOT MinIO
  credential" ERROR was specific to the bundled store and wrong there (issue #1005).

  **Verifying it** (operator recipe, any backend): issue a media URL with
  `GET /api/files/{uuid}/stream-url`, fetch it with `Range: bytes=0-1` (206), quarantine the
  file through `POST /api/admin/files/{uuid}/quarantine` and check the response says
  `presign_revoked: true` / `media_revocation.complete: true`, fetch the SAME URL again (403),
  release it, fetch again (206). The full `curl` sequence is in the docs site's Production
  Deployment page ("Verify that an issued URL stops working"). If the quarantine response says
  `false`, `media_revocation.reason` and `missing_permissions` say what to fix.

- **Fails open, visibly.** If the restricted identity cannot be provisioned (the bundled store's MinIO-compatible admin API
  unreachable, `STORAGE_PRESIGN_IDENTITY_ENABLED=false`, or another S3-compatible backend
  with no admin API), presigning silently falls back to the root client — today's pre-#907
  behavior, no regression, but inert. This is made visible: a provisioning *failure* on the bundled store
  logs an ERROR at startup and once per process on first presign (disabling the feature is
  reported once at startup at INFO, native S3 as above).

- **A failed revocation is loud, and never blocks the takedown (decision).** The database
  quarantine is what every read surface gates on (lists, detail, stream-url, search, chat,
  exports), so refusing or rolling back the takedown because storage refused a tag would leave
  the file *more* exposed. The file is always quarantined; what happened to its already-issued
  URLs is reported in three places (`backend/app/services/takedown/media_revocation.py`):
  - **The response.** Quarantine and release on the platform routes return
    `presign_revoked` / `presign_tag_cleared` plus `media_revocation`: `complete`, `reason`
    (`tag_write_failed`, `enforcement_missing` — no presign identity on the bundled store or no Deny on
    S3, `enforcement_unverified` — the bucket policy could not be read or is narrower than the
    one above, `tag_clear_failed`, `copy_removal_failed`),
    `enforcement` (`presign_identity` | `bucket_policy` | `none` | `unknown`),
    `missing_permissions`, `exposure_seconds` and one entry per object (original, thumbnail,
    playback rendition, and each removed `derived` / `bulk_export` copy, outcome `removed`).
    The **organization** routes still answer 200 but return only `action`, `complete`,
    `exposure_seconds` and a generic `reason` (`revocation_incomplete` | `restore_incomplete`):
    a tenant learns that links were not revoked, never the operator's storage permissions or
    enforcer, which stay in the audit event. `presign_revoked` is true only when every object was tagged AND
    something enforces the tag; it used to report the primary object's tag write alone, so a
    failed thumbnail tag or a deployment with nothing enforcing the tag read as revoked.
  - **The audit event** is written with outcome `partial` instead of `success`. For a file
    with no organization (readable by platform admins only) it carries the decision fields
    under `media_revocation` (`complete`, `reason`, `enforcement`, `missing_permissions`,
    `failed_objects`) and the reason as its error code. For an organization's file, whose
    events that organization's admins read through `GET /org-admin/audit-logs` and its export,
    it carries only `complete` and the generic reason (`revocation_incomplete` |
    `restore_incomplete`, also the error code); the storage detail is in the ERROR log line.
  - **The log** is an ERROR naming the missing storage actions; the admin UI shows a warning
    rather than a plain success.

- **Admin review sees the same 403.** Admins presign through the same restricted identity, so an
  admin reviewing a quarantined file's *media* also gets a 403 on its presigned URL — this is a
  deliberate decision, not a gap: a root-signed bypass for admin review would reopen a signed URL
  that outlives the review window. Admins review via the transcript text, which this mechanism
  does not touch.

- **Reads only, and only going forward.** This revokes a presigned URL's ability to be used
  again; it cannot un-download bytes a client already fetched before the tag landed.

Four cheaper mitigations were evaluated and rejected before this design: shortening the TTL
(breaks long-recording playback for legitimate viewers), a bucket-policy Deny alone (bypassed —
root-signed URLs ignore bucket policy, which is exactly why this uses a restricted *identity*
instead), rotating the signing credential (invalidates every other user's unrelated in-flight
URLs, not just the taken-down file's), and renaming/moving the object key (conflicts with
`legal_hold` blocking deletes, and isn't cleanly reversible on release).

## Deleting from a versioned bucket (object lock): permissions

Separate from the quarantine permissions above. Object lock, the storage half of a legal hold,
only works on a versioned bucket, and on a versioned bucket a plain delete leaves every old
version retrievable. Every delete path (file delete, GDPR erasure, derived-cache purge, storage
orphan sweep) therefore goes through `services/storage_versions.remove_completely`, which removes
every version and delete marker of a key and reports failure, naming what is left, when a version
survives (a legal hold or retention period). It never bypasses a lock.

| Action | Needed for |
|---|---|
| `s3:ListBucket` | finding the keys a delete selects and confirming they are gone |
| `s3:DeleteObject` | deleting the current object |
| `s3:GetBucketVersioning` | whether versions can exist (a versioned answer is cached per bucket for 5 minutes) |
| `s3:ListBucketVersions` | listing every version and delete marker of a key |
| `s3:DeleteObjectVersion` | removing each version |

Without the two version reads the delete runs but is **unverified**: an ERROR says old versions
could not be checked and a purge or erasure records it as partial, never complete. Deleting every
version is irreversible, including by the orphan sweep. A refused version listing on a bucket known to be versioned IS a failure. A key
another media file still references (a URL import's per-video thumbnail) is never deleted with
the first file; the last one to go deletes it.

## Configuration reference

| Setting | Default | Purpose |
| --- | --- | --- |
| `ABUSE_CONTACT_EMAIL` | `""` (unset) | Published intake address surfaced in the UI/API and included in owner takedown notices as the counter-notice contact. |

The legal-hold S3 object-lock is best-effort and requires the storage bucket to
be created with object-lock enabled; the DB `legal_hold` flag is always the
source of truth.
