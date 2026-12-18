/**
 * The viewer-level roles the user-management screens check.
 *
 * Which actions a row offers is not decided here: the admin user list sends them per row as
 * `allowed_actions` (`services/accounts/admin_row_actions.py`), and the table renders them.
 * Minting an elevated account (the `ELEVATED_ROLES` gate on `POST /admin/users` and
 * `POST /auth/invitations`) is super_admin-only.
 */

export const ROLE_SUPER_ADMIN = 'super_admin';

/** `auth_type` of a non-person service account (#1393): it holds tokens, never signs in. */
export const AUTH_TYPE_SERVICE = 'service';

export interface Viewer {
  uuid: string;
  role: string;
}

export function isSuperAdmin(viewer: Viewer | null | undefined): boolean {
  return viewer?.role === ROLE_SUPER_ADMIN;
}

/** Whether the viewer may create or invite `admin` / `super_admin` accounts. */
export function canAssignElevatedRoles(viewer: Viewer | null | undefined): boolean {
  return isSuperAdmin(viewer);
}
