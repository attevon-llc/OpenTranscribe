---
title: Organization content on member removal
description: What moves to an organization administrator, what is erased after a grace period, and what is left alone when an organization member's account is removed
---

![/settings > User Management: User table with actions](/img/screenshots/settings/admin-users.png)

Organization content belongs to the organization. When a member's account is deleted, or an
organization administrator hands it over, the organization-stamped rows the person owns are
re-owned by an administrator first, so deleting the account no longer destroys them. Personal
content (no organization) is not touched and goes with the account.

What moves (trashed files included): files, speaker profiles, speaker collections and clusters,
collections, tags, summary prompts, custom vocabulary, watch sources and the groups the person
owns. The rows that belong to a moved file go with it: its speakers (so the transcript keeps its
speaker names and the voiceprints are kept), its topic suggestions and its processing records.
What does not: chats, personal settings and comments (they stay with their author).
Shares and collection or tag memberships refer to rows by id, so they survive unchanged, and the
search index is re-pointed at the new owner, so search and chat keep finding the content.

- **Account deletion** (`DELETE /api/users/{uuid}` and the admin route) does it automatically for
  every organization the person is a member of. The receiving administrator is the organization's
  owner, else its longest-standing active admin. If the person is the only admin and still owns
  organization content, the deletion is refused with `409 no_transfer_target` until another admin
  exists. In the community edition nobody has an organization membership, so nothing changes.
- **Personal files wait out a grace period.** After the hand-over, an account that belongs to at
  least one organization is switched off (it cannot sign in and its sessions end) and the erase of
  its personal files is scheduled on the same ledger as the scheduled erasures above, after
  `gdpr.removed_member_grace_days` (default 14, 0 to 21; 0 erases at once). A super_admin sets it with
  `PUT /api/admin/self-erasure` (`removed_member_grace_days`) or under Settings, Privacy &
  Redaction, Removed members. The cap is the self-service one because the one-month deadline
  starts at the removal. While it runs, other people cannot reach the member's personal files
  through collection shares. An administrator can restore the account inside the period
  (Settings, Removed members, Restore, or `POST /api/admin/removed-members/{ledger_uuid}/restore`),
  which cancels the erase and switches the account back on if it was on when it was removed (an
  account an administrator had already switched off stays off); what was handed to the
  organization stays with it. Only a super_admin can restore a super_admin's account, or an
  account a super_admin removed. After the period the hourly job runs the account erasure; a file
  under a legal hold is never erased (the request is refused up front while one exists, and a
  hold placed during the wait leaves that file and keeps the account). Quarantine alone does not
  stop the erase, exactly as for an immediate account deletion: quarantine is a review state, the
  usual reason to quarantine an account's uploads is the abuse it is being removed for, and it is
  not a ground for keeping personal data under GDPR Art. 17(3). A takedown that must keep its
  evidence places a legal hold (the takedown default), and that wins. A notice that cannot be
  sent, or whose recipients cannot be looked up, never blocks the erase. The same four notices as
  above go to the administrator who removed the account and to the admins of its organizations.
  An account in no organization (every community-edition account) is still erased at once.
- **Member removal** (managed edition): the platform calls the same transfer before it removes the
  membership; core has no member-removal path of its own.
- **Legal holds.** A file under a hold is never re-owned: it is counted in `skipped_held`, and
  account deletion is still refused while the person owns a held file. Quarantine is left as it is.
- **Name conflicts.** A row whose name the recipient already uses (for example a speaker profile
  with the same name) stays with its owner and is counted in `skipped_conflict`; it is never renamed.
- **Search follows.** After the commit a background task (`org_content_transfer.restamp`, utility
  queue) re-points the search documents at the new owner. It retries with exponential backoff
  (up to 8 times, 15 minutes at most between tries) on OpenSearch errors and survives a lost
  worker, and a re-run changes nothing already moved.
- **Audit.** The organization's audit log shows `org.content.transfer` with the counts, never a title.
- **Hand-over time.** Each moved row records when it changed hands (`owner_since`). If the
  receiving administrator's own organization data was erased earlier, the daily erasure
  reconciliation counts handed-over rows from the hand-over, so they are not taken for a
  restore of the erased data and are not re-erased.
- **Stored objects do not move.** A recording's objects keep their keys (`user_<uploader id>/file_<id>/...`)
  and a profile photo keeps `avatars/<uploader id>/...`. Erasing the uploader's account later
  destroys only the objects of the files and profiles that erasure covers: it removes the whole
  `user_<id>/` and `avatars/<id>/` prefixes only when nothing under them belongs to another account
  or is held. Otherwise it removes each erased file's own directory, wherever its keys live, and
  every other object under those prefixes except the surviving files' directories and the
  surviving profiles' photos: objects no recording names (an old `user_<id>/youtube_<video id>/`
  thumbnail, a directory a failed upload left, a replaced photo) are the subject's data too. The
  receipt counts the same objects, and the same goes for unfinished uploads and the media mirror.

How erasure itself works, and its receipts, are in [GDPR Erasure and Receipts](./gdpr-erasure.md).

This screen belongs to the organization administration of the managed edition. The open-source build shares through groups, shared collections, shared speaker profiles and shared prompts.
