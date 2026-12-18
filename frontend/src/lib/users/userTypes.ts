import type { AuthType } from '$lib/api/invitations';

/** One row of `GET /admin/users` as the user table renders it. */
export interface TableUser {
  uuid: string;
  email: string;
  role: string;
  created_at: string;
  last_login?: string | null;
  is_active?: boolean;
  full_name?: string;
  /** local, ldap, oidc, pki, service. */
  auth_type?: string;
  allow_local_fallback?: boolean;
  email_verified?: boolean;
  email_verified_at?: string | null;
  /** pending, approved, rejected. */
  approval_status?: string;
  approved_at?: string | null;
  account_expires_at?: string | null;
  /** What this viewer may do on the row (server-computed). */
  allowed_actions?: string[];
}

/** What the add-user form hands the table when it is submitted. */
export interface NewUserValues {
  username: string;
  email: string;
  password: string;
  role: string;
  authType: AuthType;
  /** Only a local account holds a password. */
  needsPassword: boolean;
}
