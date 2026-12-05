/**
 * Which admin actions the user-management table offers, per viewer and target row.
 *
 * The server stays the authority; this is the table's one statement of what to offer,
 * so every rule can be read and tested in one place. When a backend gate changes,
 * change the matching line here and its row in `rowPermissions.test.ts`.
 *
 * - Role change, MFA reset, identity link and the local-fallback flag are
 *   super_admin-only (`get_current_active_superuser`; `PUT /users/{uuid}` strips
 *   `allow_local_fallback` from anyone else), as is minting an elevated account
 *   (the `ELEVATED_ROLES` gate on `POST /admin/users` and `POST /auth/invitations`).
 * - Lock, session termination, account edits (password, expiration) and delete refuse
 *   a super_admin target unless the caller is one too (`admin_accounts.py`
 *   `_targets_a_super_admin_without_authority`, `users_admin_edit.py`).
 * - A local password exists only where `auth.utils.local_password_allowed` allows it.
 * - Unlock and file recovery are admin-tier with no target restriction, so the table
 *   offers them on every row but the viewer's own; they have no flag here.
 * - A service account (#1393) has no password, MFA, role or external identity: the server
 *   refuses those, so the table does not offer them. Lock, delete and expiration stay.
 * - Identity linking refuses a super_admin target unconditionally (local-only by design).
 */

export const ROLE_SUPER_ADMIN = 'super_admin';

/** `auth_type` of a non-person service account (#1393): it holds tokens, never signs in. */
export const AUTH_TYPE_SERVICE = 'service';

/** `AUTH_TYPES_SUPPORT_LOCAL_FALLBACK` in `backend/app/auth/constants.py`. */
const LOCAL_FALLBACK_AUTH_TYPES: readonly string[] = ['pki', 'oidc'];

export interface Viewer {
  uuid: string;
  role: string;
}

export interface ManagedUser {
  uuid: string;
  role: string;
  auth_type?: string;
  allow_local_fallback?: boolean;
  is_active?: boolean;
}

export interface RowActions {
  changeRole: boolean;
  toggleLocalFallback: boolean;
  resetPassword: boolean;
  lock: boolean;
  forceLogout: boolean;
  resetMfa: boolean;
  linkIdentity: boolean;
  editExpiration: boolean;
  delete: boolean;
}

const NO_ACTIONS: RowActions = Object.freeze({
  changeRole: false,
  toggleLocalFallback: false,
  resetPassword: false,
  lock: false,
  forceLogout: false,
  resetMfa: false,
  linkIdentity: false,
  editExpiration: false,
  delete: false,
});

export function isSuperAdmin(viewer: Viewer | null | undefined): boolean {
  return viewer?.role === ROLE_SUPER_ADMIN;
}

/** Whether the viewer may create or invite `admin` / `super_admin` accounts. */
export function canAssignElevatedRoles(viewer: Viewer | null | undefined): boolean {
  return isSuperAdmin(viewer);
}

/** `auth.utils.local_password_allowed`: local, or pki/oidc with the per-user fallback. */
export function localPasswordAllowed(target: ManagedUser): boolean {
  if (target.auth_type === 'local') return true;
  return (
    LOCAL_FALLBACK_AUTH_TYPES.includes(target.auth_type ?? '') &&
    Boolean(target.allow_local_fallback)
  );
}

/**
 * The actions offered on `target`'s row. The viewer's own row offers none: the table
 * renders it as "current user", and the server refuses self role change and delete.
 */
export function permittedRowActions(
  viewer: Viewer | null | undefined,
  target: ManagedUser
): RowActions {
  if (!viewer || viewer.uuid === target.uuid) return NO_ACTIONS;

  const superAdmin = isSuperAdmin(viewer);
  const targetOutranksViewer = target.role === ROLE_SUPER_ADMIN && !superAdmin;
  const service = target.auth_type === AUTH_TYPE_SERVICE;
  const fallbackCapable = LOCAL_FALLBACK_AUTH_TYPES.includes(target.auth_type ?? '');

  return {
    changeRole: superAdmin && !service,
    // Enabling is accepted only for pki/oidc (`assert_local_fallback_settable`);
    // disabling is always accepted.
    toggleLocalFallback: superAdmin && (fallbackCapable || Boolean(target.allow_local_fallback)),
    resetPassword: localPasswordAllowed(target) && !targetOutranksViewer,
    lock: target.is_active !== false && !targetOutranksViewer,
    forceLogout: !targetOutranksViewer,
    resetMfa: superAdmin && !service,
    linkIdentity: superAdmin && !service && target.role !== ROLE_SUPER_ADMIN,
    editExpiration: !targetOutranksViewer,
    delete: !targetOutranksViewer,
  };
}
