# frontend/src/components/users

## Purpose

Children of `components/users/UserManagementTable.svelte` (the coordinator). Currently
`PasswordResetModal.svelte`: an admin setting a new local password on another account
(`PUT /users/{uuid}`), mounted only while open so every open starts with empty fields.

## Conventions / patterns

- What a row may offer is the server's: `GET /admin/users` sends `allowed_actions` per row and the table renders
  them (see `src/lib/users/CLAUDE.md`). Don't re-implement a gate in a component; `$lib/users/rowPermissions.ts`
  holds only the viewer-level role checks.

## Parts of the table

`UserManagementTable` coordinates; `UserCreateForm` and `UserInviteForm` (inside `UserFormPanel`, which owns the
shared form rules), `UserRow` + `UserRowActions` (cells and action buttons, actions passed as a slot),
`UserTableFrame` (scroll wrapper, header slot, shared table and icon-button rules), `PendingInvitations`
and `UsersLoading` render. Rules for elements a part receives through a slot are reached with `:global`
under the part's own root; keep new row styles in the part that renders the element.
