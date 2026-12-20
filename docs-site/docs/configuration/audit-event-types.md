---
title: "Audit event types"
description: "Audit event types"
---

Part of [Authentication, audit and quarantine settings](../user-guide/admin-authentication-settings.md).

### Tracked Event Types

| Category | Events |
|----------|--------|
| **Authentication** | `auth.login.success`, `auth.login.failure`, `auth.logout`, `auth.logout.all` |
| **MFA** | `auth.mfa.setup`, `auth.mfa.verify`, `auth.mfa.disable`, `auth.mfa.backup_used` |
| **Password** | `auth.password.change`, `auth.password.reset_request`, `auth.password.reset_complete`, `auth.password.expired` |
| **Account lifecycle** | `auth.account.lockout`, `auth.account.unlock`, `auth.account.disabled`, `auth.account.expired` |
| **Tokens** | `auth.token.refresh`, `auth.token.revoke`, `auth.token.reuse` (a refresh token that was already used came back, and its session was ended), `auth.token.verify` |
| **Sessions** | `auth.session.created`, `auth.session.expired`, `auth.session.terminated`, `auth.session.limit_exceeded` |
| **Banner** | `auth.banner.acknowledged` |
| **Admin** | `admin.user.create`, `admin.user.update`, `admin.user.delete`, `admin.role.change`, `admin.settings.change` |
| **Content moderation** | `admin.file.quarantine`, `admin.file.release` (also written when an organization administrator acts on their own organization's files; the event records the actor's role and which authority held the file; outcome `partial` with `details.media_revocation` when storage could not revoke, or restore, the file's already-issued media links), `admin.file.remove` (the destruction of a file whose takedown was upheld; ids and counts only, outcome `partial` when a stored copy survived), `admin.takedown_notice.create`, `admin.takedown_notice.update`, `admin.takedown_notice.notify`, `admin.takedown_notice.export` (notice records: ids, the notice type and counts only, never the basis or a reason) |
| **Data integrity** | `admin.data_integrity.purge` (a forced orphan purge) |
| **Legal holds** | `content.hold.place`, `content.hold.release` (scope and file count; never the reason or matter reference), `content.hold.refused` (the action attempted and who holds it), `content.hold.annotation` (a comment was added to a held file: the comment id and who holds the file, never its text), `content.transcript.edit` (written before 0.7.0 when a held file's transcript was edited; a held file now refuses edits, so it is no longer recorded) |
| **Audit** | `audit.export` (an audit log was exported: platform or organization scope, format, row count, whether it was truncated) |
| **Collections** | `collection.visibility.change` (a collection was restricted or opened up: the new mode and how many members lost sight of it, never its name), `collection.membership.change` (files were added to or removed from a collection: the counts, up to 100 file ids, and `details.source`: `manual`, `auto_label` or `bulk_group`; the file or collection name is never recorded), `resource.share` and `resource.unshare` (a collection or tag was shared: the typed `resource_type`, `resource_uuid` and `tenant_scope` fields identify it) |
| **Content access** | `content.file.view`, `content.media.access` (`details.kind`: `stream_url`, `download_prepare`, `download_stream`), `content.export` (format, surface and file count; `details.surface` is `transcript` (also a Markdown, Word or PDF export, named by `details.format`), `subtitles`, `summary`, `chat` or `bulk`, and a bulk export writes one event per file). Opening a recording is `surface: detail`, and its thumbnail, captions and transcript pages are part of that one view. Recorded only while [content access auditing](../compliance/audit-log.md#content-access-auditing) is on |
| **Transcripts** | `transcript.view_unredacted` (a transcript was revealed past the owner's redaction policy) |
| **Prompt sharing** | `prompt.share`, `prompt.unshare`, `prompt.clone` |
| **User credentials** | `user.credential.set`, `user.credential.delete` (a user saved or removed their own pyannote.ai key; the key itself is never recorded) |

A few of these are worth knowing about specifically:

- **`auth.login.failure` with `error_code: ACCOUNT_LINK_REFUSED`** is an external identity that
  was refused a takeover of an existing account by email match — see
  [Account linking](../authentication/overview#account-linking).
- **`auth.session.limit_exceeded`** records the concurrent-session cap (FedRAMP AC-10), whether
  the policy evicted the oldest session or rejected the new one.
- **`admin.role.change` with an actor of `idp_login` or `directory_sync`** is a privilege change
  driven by a directory group mapping rather than by a person.
- **Login-banner refusals are deliberately not audited per request** — they would fire on every
  request of every pre-acknowledgment session. The acknowledgment itself is the artefact.

### What the audit log records

| Event | When |
|---|---|
| `content.hold.place` | A hold is placed. Recorded in the same transaction as the hold, whatever the content-auditing switch says. Carries ids and counts, never the reason. |
| `content.hold.release` | A hold is released, the same way. |
| `content.hold.refused` | A change, delete or reprocess of a held file was refused. Carries the action that was tried (for example `segment_edit`, `file_update`, `tag_add`) and who holds it. Best-effort: written outside the refused request. |
| `content.hold.annotation` | A comment was added to a held file. Recorded in the comment's own transaction. |

`content.transcript.edit` was recorded for edits to held files before 0.7.0 and is no longer
written; earlier rows stay and keep their label. To see everything that happened to one file, filter
the audit log by its file ID (see [Audit Log Viewer](../compliance/audit-log.md#audit-log-viewer)).

## Audit events

`privacy.consent.grant`, `privacy.consent.withdraw`, `privacy.profile.restrict`,
`privacy.notice.change`, `privacy.preset.apply`, `privacy.export.requested`,
`privacy.export.completed`, `privacy.export.downloaded`, `privacy.dsr.received`,
`privacy.dsr.status_change`, `speaker_profile.delete`. Optionally, viewing a profile is logged
(`audit.content_access.enabled`, off by default; on in both compliance presets). Events carry
identifiers and codes only, never names or message text.
