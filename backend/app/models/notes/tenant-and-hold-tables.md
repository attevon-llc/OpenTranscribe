# Tenant-owned, hold and takedown tables

Detail moved out of `backend/app/models/CLAUDE.md`.

## `Tag` belongs to a TENANT; `Tag.name` is NOT unique (`v374_add_tag_user_id`, `v420_add_tag_organization_id`, #1050)

Three kinds: **system** = `user_id IS NULL AND organization_id IS NULL` (seeded `Important`,
`Meeting`, `Interview`, `Personal`, in every tenant); **personal** = `organization_id IS NULL`,
`user_id` = owner; **organization** = `organization_id` set, shared by every member, `user_id` =
creator (attribution only, NULL once that account is gone, so `user_id IS NULL` alone does NOT mean
system: use `tag_scope.is_system_tag` / `system_tag()` in `services/tags/tag_scope.py`). Uniqueness
is one partial unique index per kind: `uq_tag_user_name`, `uq_tag_org_name`, `uq_tag_system_name`.

- **Never look a tag up by name alone**: scope by tenant (`tag_scope.owned_or_system(user_id,
  organization_id)`, ordered `tenant_first()` so a tenant row beats the system row) or join through
  `FileTag`.
- A tag created in a background task goes in the **file's** tenant (`MediaFile.organization_id`),
  credited to the file owner.
- A merge never crosses tenants except *into* a system tag (`tag_operations.TagTenantMismatchError`).
- User deletion deletes personal tags and de-attributes org tags
  (`services/accounts/user_deletion_service.py`, `services/privacy/gdpr_erasure_steps.py`
  `_delete_owner_scoped_rows`); `erase_organization` deletes the org's tags (plain FK).

## `Collection` belongs to a TENANT (`v422_add_collection_tenancy`, #1051)

**personal** = `organization_id IS NULL`, `user_id` = owner; **organization** = `organization_id`
set, shared by every member (members are editors; creator and org admins are owners:
`collection_visibility.collection_permission_ranks`), `user_id` = creator, NULL once that account is
gone (`ck_collection_owner_or_org` keeps a personal row owned). Names are unique per tenant
(`uq_collection_user_name`, `uq_collection_org_name`).

- Create in the request's tenant (`ctx.org_id`), or on background paths the **file's** tenant.
- Scope any "the caller's collections" lookup with
  `PermissionService.collection_tenant_pred(user_id, org_id)`, never `Collection.user_id == uid` alone.
- Never put a file into a collection of another tenant.
- User deletion/erasure deletes personal collections and de-attributes org ones; `erase_organization`
  deletes the org's.

## `ContentHold` / `ContentHoldFile` (`v447`, #1276, `models/content_hold.py`)

An ORGANIZATION's holds: scope `file` or `collection`, active while `released_at IS NULL`, released
never deleted. `organization_id` CASCADEs; `collection_id` and both actor keys SET NULL (the hold
outlives its collection and admins as history). `reason` / `matter_ref` are administrator text:
never in an audit event, a socket message or a file response. The platform's own hold is
`media_file.legal_hold`; "is this file held by anyone" is `services/holds/hold_guard.py` and nowhere
else (`tests/unit/tooling/test_hold_guard_single_source.py` fails on a new reader of the flag). A collection
hold lists its files in `content_hold_file`; a file added later is covered by the `after_insert`
listener on `CollectionMember` at the bottom of `models/content_hold.py`.

## `MediaFile` quarantine and takedown

- `is_quarantined` (DMCA/abuse takedown) is **independent of** `status`; `pre_quarantine_status`
  restores the prior value on release. A takedown never deletes rows.
- `takedown_origin` (`platform` | `organization`, v442, #1253) records WHO holds the file: an
  organization administrator can release only what an organization placed. Written by
  `takedown_service` only; a trigger keeps it consistent with the two flags (held with no origin reads
  as `platform`, nothing held means NULL). Authority rules: `services/takedown/takedown_authority.py`.
- **A release wipes the live columns** (`quarantine_reason`, `quarantined_at`, `quarantined_by`); the
  durable history is `takedown.py` (`TakedownNotice` / `TakedownNoticeFile` / `TakedownNotification`,
  #1254), written in the same transaction as the flags by
  `services/takedown/takedown_notice_service.py`. Its FKs are `SET NULL` with snapshot uuids beside
  them (CASCADE would delete the evidence with the file, NO ACTION would block a purge); it has no
  column for a requester's name or contact, and a notice's status is derived from its links.

## `Task`: one ACTIVE row per `(media_file_id, task_type)` (`v448`, #1185)

Partial unique index `TASK_ACTIVE_INDEX`; file-less rows are exempt. Four writers meet it and each
takes the conflict deliberately, never with a bare `except IntegrityError`:
`services/jobs/task_status.create_task_record` supersedes the file's older active row of the step
(`superseded by <new id>`) in the insert's transaction and retries a lost race; `update_task_status`
and the false-positive reset go through `task_row_supersede.reopen_if_slot_free` (a finished row is
not reopened beside a newer active one, nor under a newer completed one the sweep would fail again;
the UPDATE runs in a SAVEPOINT); `task_row_supersede.resolve_superseded_task_rows` is the
health-check sweep. Match the violation with `is_active_row_conflict`.
