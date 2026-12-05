---
title: Authentication, audit and quarantine settings
description: Super admin settings for sign-in sources, SCIM, MFA, the audit log and quarantine
---

# Authentication, audit and quarantine settings

These sections of the [Admin Panel](./admin-panel.md) configure how people sign in and record what happens. Most are **super admin** only.

## Authentication Configuration

**Super Admin only.** The **Authentication** section (re-run the first-run wizard from its header) configures every identity source at
runtime, without restarting services. Precedence is **database → environment variable → coded
default**, so once you save a panel the stored value wins.

### Tabs

| Tab | Purpose |
|-----|---------|
| **Local Auth** | Local password login, self-registration, password policy, MFA enforcement, account lockout, login banner |
| **LDAP/AD** | Directory connection, search base, bind credentials, attribute mapping, admission and admin groups |
| **OIDC** | Any OpenID Connect provider — discovery URL, client ID/secret, callback, roles claim, token-validation controls |
| **PKI/Certificate** | X.509 settings, CA path, trusted proxies, mode, revocation checking |
| **Trusted Header** | Identity asserted by a trusted reverse proxy (see [Trusted-header (proxy)](../authentication/proxy)) |
| **SAML 2.0** | SAML 2.0 service provider — IdP metadata/entity ID, ACS/SLS endpoint settings, attribute mapping, admission groups (same group-list syntax as OIDC) |
| **Group mappings** | Bind LDAP/OIDC group claims to an in-app group and/or a role grant, with a dry-run tester ([IdP group mapping](../authentication/groups)) |
| **SCIM provisioning** | Bearer tokens for SCIM 2.0 provisioning from an IdP — create, view status, and revoke (see [SCIM Provisioning](#scim-provisioning)) |
| **Directory sync** | Periodic reconciliation of LDAP-backed accounts against the directory: disables accounts the directory no longer reports and re-applies group mappings (off by default; has a dry-run mode and a cap on disables per run) |
| **Sessions** | Token lifetimes, idle and absolute session timeouts, concurrent-session limit and policy |
| **Auth Email** | Which email configuration carries authentication mail (see [Auth email designation](#auth-email-designation)) |
| **Change history** | Who changed which auth setting, and when |

Each tab has **Save**, and LDAP and OIDC have **Test Connection** to verify before committing.

Two behaviours worth knowing:

- **Secrets are never sent back to the browser.** A sensitive field shows "configured — leave
  blank to keep it"; the API returns `null` plus an `is_set` flag rather than a placeholder.
- **A typo'd key is rejected.** Writes are validated against a per-category schema, and
  incoherent combinations (self-registration on with local login off) are refused with a message
  naming which switch to change first.

The **Change history** tab reads `auth_config_audit` in PostgreSQL and shows configuration changes with
the account that made each one. It is a different source from the **Audit Logs** section below,
which streams security events from OpenSearch and carries no configuration changes.

```mermaid
flowchart LR
    A[Super admin saves config] --> B[auth_config row updated + audited]
    B --> C[Next auth request reads new config]
    C --> D{Identity source}
    D -->|local| E[Password + policy + optional MFA]
    D -->|ldap| F[Directory bind + group mapping]
    D -->|oidc| G[Auth-code + PKCE, ID token verified]
    D -->|pki| H[Certificate via trusted proxy]
```

### Auth email designation

Password resets, invitations and email-verification links need a mail transport. The provider
rows themselves live in **Settings → Watch Sources → Email configurations**; one of them is
*designated* to carry authentication mail at **Settings → Authentication → Auth Email** (super
admin only). Clearing the designation falls back to the `SMTP_*` environment transport. When
neither exists, a warning appears on that tab, on the Invite form and in the first-run wizard
summary; see [Email delivery](../authentication/email-delivery.md). A designation naming a missing or disabled
configuration is rejected when you save it, and deleting or disabling the designated row is
refused while it holds the designation.

### SCIM Provisioning

The **SCIM** tab manages the bearer tokens that authenticate an identity provider's SCIM 2.0
push provisioning against `/scim/v2` — this is the only place tokens are created, viewed, or
revoked. See [SCIM 2.0 provisioning](../authentication/overview#scim-20-provisioning) for the
protocol-level detail.

| Field | Description |
|-------|--------------|
| **Name** | A label to tell tokens apart (e.g. "Okta production") |
| **Expires** | Optional expiry date; leave blank for a token that never expires |
| **Status** | Active or Revoked |
| **Last used** | Timestamp of the most recent SCIM request authenticated with this token |

Click **Add Token** to create one. The plaintext token is shown exactly once, immediately after
creation — only its SHA-256 digest is stored, so if it's lost there is no way to retrieve it,
only to revoke it and create a replacement.

**Rotating a token** means creating a new one, updating the directory's SCIM connector to use
it, and then revoking the old one — there is no in-place "regenerate" that keeps the same token
row. Revocation is one-way and immediate: every SCIM request bearing that token is refused from
that point on.

A SCIM connector authenticated this way can create, update, and deactivate user accounts, but it
can never create or modify a `super_admin`, and it can never write a role directly — group
membership it creates is tagged `source='scim'`, kept separate from LDAP/OIDC directory-sync
reconciliation. Deactivating a user (`active: false` or `DELETE`) disables the account and
revokes its sessions without deleting it or its transcripts.

### Service tokens

Programs that call the API without a person signing in use a **service token** issued to a
**service account** (super_admin only). A service account cannot sign in, never becomes a
person, and shows in Settings → User Management, where it can be deactivated or deleted. Scopes, limits,
rotation, revocation and every error code are on
[Service tokens for API clients](../authentication/service-tokens.md).

## Security Settings

The **Security** section in the user settings area manages per-user MFA. Deployment-wide
security policy lives in the Authentication section above.

### MFA setup flow

1. A super admin enables MFA at **Authentication → Local Auth → Multi-Factor Authentication (MFA)** (**Enable TOTP-based MFA**; **Require MFA for administrators** and **Require MFA for all users** make it mandatory)
2. Users see the MFA setup option in their **Security** settings
3. Click **Enable MFA** to generate a QR code
4. Scan with any TOTP authenticator app (Google Authenticator, Microsoft Authenticator, Authy)
5. Enter the 6-digit code to confirm
6. Save the generated **backup codes** — they are shown only once

### MFA details

- **Standard**: RFC 6238 TOTP, 6-digit codes, single-use (a code cannot be replayed inside its
  step window)
- **Backup codes**: one-time-use recovery codes; a code used to disable MFA is consumed
- **Disable**: requires a valid TOTP code or backup code
- **Required MFA is enforced at the server.** With `mfa_required` on, a user who has not
  enrolled receives an enrolment-scoped half-token that authorizes only the two setup endpoints
  — an API client that ignores the hint gets no session
- **External IdP users**: PKI and OIDC users bypass local MFA **only when they authenticated
  with their native method**. If such an account falls back to a local password, local MFA
  applies
- **Admin reset**: Settings → User Management → Reset MFA clears a user's enrolment so they can re-enrol

### Active sessions

Every user sees their own sessions (device, IP, last activity) in **Settings → Profile & Security** and can
revoke any of them. Admins can list and revoke another account's sessions from the Users
section; changing a credential or a privilege revokes sessions automatically.

## Audit Log Viewer

**Super Admin only.** The **Audit Logs** section provides a searchable, filterable view of all authentication and administrative events.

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
| **Content moderation** | `admin.file.quarantine`, `admin.file.release` (also written when an organization administrator acts on their own organization's files; the event records the actor's role and which authority held the file; outcome `partial` with `details.media_revocation` when storage could not revoke, or restore, the file's already-issued media links), `admin.takedown_notice.create`, `admin.takedown_notice.update`, `admin.takedown_notice.notify`, `admin.takedown_notice.export` (notice records: ids, the notice type and counts only, never the basis or a reason) |
| **Data integrity** | `admin.data_integrity.purge` (a forced orphan purge) |
| **Legal holds** | `content.hold.place`, `content.hold.release` (scope and file count; never the reason or matter reference), `content.hold.refused` (the action attempted and who holds it), `content.hold.annotation` (a comment was added to a held file: the comment id and who holds the file, never its text), `content.transcript.edit` (written before 0.7.0 when a held file's transcript was edited; a held file now refuses edits, so it is no longer recorded) |
| **Audit** | `audit.export` (an audit log was exported: platform or organization scope, format, row count, whether it was truncated) |
| **Collections** | `collection.visibility.change` (a collection was restricted or opened up: the new mode and how many members lost sight of it, never its name), `collection.membership.change` (files were added to or removed from a collection: the counts, up to 100 file ids, and `details.source`: `manual`, `auto_label` or `bulk_group`; the file or collection name is never recorded), `resource.share` and `resource.unshare` (a collection or tag was shared: the typed `resource_type`, `resource_uuid` and `tenant_scope` fields identify it) |
| **Content access** | `content.file.view`, `content.media.access` (`details.kind`: `stream_url`, `download_prepare`, `download_stream`), `content.export` (format, surface and file count; `details.surface` is `transcript` (also a Markdown, Word or PDF export, named by `details.format`), `subtitles`, `summary`, `chat` or `bulk`, and a bulk export writes one event per file). Opening a recording is `surface: detail`, and its thumbnail, captions and transcript pages are part of that one view. Recorded only while [content access auditing](#content-access-auditing) is on |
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

### Content access auditing

The `content.*` events record who opened a recording, asked for its media or exported a
transcript. They are written in large numbers, so they are **off by default**: a **super admin**
turns them on with **Content access auditing** at the top of the Audit Logs section, with no
environment variable and no restart (it takes effect within about 30 seconds). Collection
visibility and membership changes, placing and releasing a legal hold, and a comment added to a
held file (`content.hold.annotation`) are not governed by this switch: they are recorded whether it
is on or off, and they are recorded **in the same database transaction as the change**. If the
event cannot be written to the database, the change is not made either. If the audit log itself
(the search index behind this viewer) is unavailable, the change goes ahead and the event waits in
the database; it is delivered when the audit log is back, retried every minute or so with a growing
delay, and appears here once, never twice. An event still waiting after 15 minutes (or one the
audit log refused) is reported at error level in the server log and by the
`audit_outbox_stuck_events` metric (see [Audit record integrity](../operations/audit-integrity.md#governance-audit-outbox)). Other events,
including the content-access events below and a refused action on a held file
(`content.hold.refused`), are still written after the request on a best-effort basis: if that
write fails, the event is missing and only a server log line remains.

- A repeat view of the same recording, or a repeat request for its stream URL, by the same person
  within 15 minutes is recorded once. Downloads and exports are never collapsed: each is a copy
  leaving the system.
- No event ever contains transcript text, a filename or title, a collection name or a hold's
  reason. Events carry ids, kinds, counts and formats; the file or collection is identified by
  `resource_type` and `resource_uuid`, and `tenant_scope` says whether it belongs to an
  organization or to one person's personal workspace.
- An event about a file in an organization carries that organization's id, so its organization
  admins see it. An event about a file in someone's personal workspace is never shown to the
  administrators of the organizations that person belongs to.
- Under a support-access grant the event records the grant's id.
- **Storage:** roughly 0.8 KB per event. With the de-duplication above an active user writes about
  34 KB a day, so about 1 GB a month for 1,000 active users (one index shard, no replicas, one
  index per month, kept until an operator removes it; there is no automatic purge). The switch shows this estimate.
- A deployment edition can withhold the feature; the switch then says so, and nothing is
  recorded even when it is on.

### Filtering

Filter logs using any combination of:

- **Start Date / End Date** -- Date range picker
- **Event Type** -- Dropdown of all tracked event types
- **Outcome** -- Success or Failure

Click **Apply** to reload with the selected filters.

### Log Table Columns

| Column | Description |
|--------|-------------|
| Time | Timestamp in compact locale format |
| Event | Event type code (e.g., `auth.login.success`) |
| User | Username associated with the event |
| Status | OK or FAIL badge |
| IP | Source IP address |
| Details | Click `...` to view full JSON event details in a modal |

### Exporting

Export filtered logs in **CSV** or **JSON** format using the export buttons. The downloaded file is named `audit-logs-YYYY-MM-DD.{format}`.

The export holds up to **10,000** of the newest matching events, with the same columns in both views (time, event, outcome, user, target user, organization, tenant scope, resource type and id, address, user agent, error code, details). A larger result is cut at that cap: narrow the dates or the filters to get the rest. CSV cells that start like a spreadsheet formula are neutralised. Every export is itself an audit event (`audit.export`: the format and the row count, never the rows).

### Organization audit log

An **organization administrator** has their own screen, **Settings > Audit log**, shown when the deployment edition enables it (the `org.audit_logs` capability; it does not appear in the community edition, which has no organizations). It reads only that organization's events, and never the events of anyone's personal workspace, even a member's.

- **Filters:** dates, event, outcome, a **member** (searched from your organization's members) and a **file or collection ID**. Paste a file's ID to see everything that happened to it: who opened it, requested or downloaded its media, exported it, added it to a collection or shared it.
- **Names:** the log stores ids only. The screen resolves a person's name and a file's or collection's title when you open it, and only inside your organization: a person who left, or a file that was deleted, shows as an id.
- **Content access events** (`content.*`) appear only while a super admin has turned on [content access auditing](#content-access-auditing); the event list offers them only on deployments that can record them.
- **Export** (**CSV** or **JSON**, the same 10,000-row cap) adds the resolved names as extra columns. It is behind its own capability, so a deployment can offer the screen without the download; without it the buttons are hidden and the API answers 404. A platform administrator without an organization role cannot use either.


### Legal holds

Platform administrators and, where organizations exist, organization administrators place and release holds under **Settings > Legal holds**. What a hold freezes, who can release it and how it differs from quarantine, trash and erasure is in [Legal holds](./legal-holds.md).

### Quarantine (takedown)

A platform administrator takes files down in either of two places, with the same form (a reason,
the notice it acts on or "operator action", an optional legal hold, and optionally emailing the
owners):

- **Gallery:** select the files and choose **Quarantine** from the **Organize** menu.
- **Settings > Quarantine:** choose **Quarantine files**, then type part of a title or file name
  and pick each file from the list (every tenant's files, each with its owner and organization).
  The picked files show as chips you can remove before submitting. Nobody needs a file's ID.

The same screen lists what is quarantined and releases it. How quarantine differs from a legal
hold is in [Legal holds](./legal-holds.md#hold-quarantine-trash-and-deletion-compared).
