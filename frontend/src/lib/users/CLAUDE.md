# src/lib/users — user-management table logic

## Purpose

The logic behind `components/users/UserManagementTable.svelte` and `components/users/`, kept out of the
component so each rule is testable without rendering it.

## Key files

- `rowPermissions.ts` — the viewer-level role checks (`isSuperAdmin`, `canAssignElevatedRoles`).
  **Which actions a row offers is the server's**: `GET /admin/users` sends `allowed_actions` per
  row (`backend/app/services/accounts/admin_row_actions.py`, tested there), and the table renders
  them; there is no copy of the gates here.
- `accountActions.ts` — `createAccountActions(confirmDialog, onRefresh)`: the per-row mutations
  (role, delete, local-fallback flag, expiry, lock/unlock, force logout, MFA reset). Each reports
  through a toast, surfaces the backend `detail` verbatim, and refetches only when the rendered row
  is now wrong. Which actions a row _offers_ is the row's `allowed_actions`, not this module. The
  lock/unlock/force-logout/MFA-reset group lives in `accountSessionActions.ts`; both share the
  `AccountActionContext` (translator, dialog, pending-row marker, refetch) from
  `accountActionContext.ts`.
- `invitationsController.ts` — `createInvitationsController(confirmDialog)`: the invite form, the
  pending list and revocation. The invitation `status` is server-computed and rendered, never
  re-derived from `expires_at` / `used_at`.
- `accountExpiry.ts` (date-input <-> `account_expires_at`; a date means that day's last second).
  The search box is answered by the server (`GET /admin/users?q=`), not filtered here.

## Conventions / patterns

- The table **coordinates**; the controllers are **per-mount factories** (`create*`), not module
  singletons, so two mounts never share pending state.
