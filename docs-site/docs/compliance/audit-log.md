---
title: "Audit log"
description: "Audit log"
---

Part of [Authentication, audit and quarantine settings](../user-guide/admin-authentication-settings.md).

## Audit Log Viewer

**Super Admin only.** The **Audit Logs** section provides a searchable, filterable view of all authentication and administrative events.

Tracked Event Types: see [Audit event types](../configuration/audit-event-types.md).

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
`audit_outbox_stuck_events` metric (see [Audit record integrity](../operations/audit-outbox.md#governance-audit-outbox)). Other events,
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
  index per month, pruned with the other audit indices by `AUDIT_LOG_RETENTION_DAYS`, never by default; see [Audit record integrity](../operations/audit-integrity.md#retention)). The switch shows this estimate.
- A deployment edition can withhold the feature; the switch then says so, and nothing is
  recorded even when it is on.

### Filtering

Filter logs using any combination of:

- **Start Date / End Date** -- Date range picker
- **Event Type** -- Dropdown of all tracked event types
- **Outcome** -- Success or Failure

Click **Apply** to reload with the selected filters. The log pages by cursor: **Load more** fetches the
next page (the API returns `next_cursor`, passed back as `cursor`; there is no `offset`; `limit` is at most 1000).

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

Platform administrators and, where organizations exist, organization administrators place and release holds under **Settings > Legal holds**. What a hold freezes, who can release it and how it differs from quarantine, trash and erasure is in [Legal holds](../user-guide/legal-holds.md).

### Quarantine (takedown)

A platform administrator takes files down in either of two places, with the same form (a reason,
the notice it acts on or "operator action", an optional legal hold, and optionally emailing the
owners):

- **Gallery:** select the files and choose **Quarantine** from the **Organize** menu.
- **Settings > Quarantine:** choose **Quarantine files**, then type part of a title or file name
  and pick each file from the list (every tenant's files, each with its owner and organization).
  The picked files show as chips you can remove before submitting. Nobody needs a file's ID.

The same screen lists what is quarantined and releases it. How quarantine differs from a legal
hold is in [Legal holds](../user-guide/legal-holds.md#hold-quarantine-trash-and-deletion-compared).

#### Removing a file whose takedown was upheld

A takedown hides a file and keeps it. When the notice is upheld (recorded on the notice, under
**Settings > Takedown notices**) the operator can end it in deletion with the API, as an instance
administrator: `POST /api/admin/files/{uuid}/remove`, with an optional `reason` in the body. There is
no button for it yet. It is irreversible: the file, its transcript and every stored copy are
destroyed, the chat answers that drew on the file are emptied like an erasure would, and each notice
record of the file is closed as `removed` (the records outlive the file). It refuses a takedown that
is not upheld (409), and a file another legal hold still covers (409 `FILE_UNDER_LEGAL_HOLD`; release
that hold first). If a release or a new hold lands while the stored copies are being destroyed, the file
is kept and the answer says `removed: false`. It is audited as `admin.file.remove`. Releasing a takedown and deleting the file
afterwards is an ordinary delete, which keeps the chat answers. The policy and the exact checks are in
[Abuse, DMCA and takedown](https://github.com/attevon-llc/OpenTranscribe/blob/master/docs/security/abuse-and-takedown.md).
