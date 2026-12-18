"""Re-authentication for a destructive request: the caller proves who they are again (#1354 D4).

Used by the account holder's own erasure request (#1354) and by an organization admin's
scheduled member or organization erasure (#1105). The caller re-authenticates in the request
itself: their password (an account that can sign in with one) or a current TOTP code (an account
with MFA enabled). An account with neither route -- an SSO-only account without MFA -- gets ``reauth_unavailable`` and
is pointed at the operator, rather than being let through on the session alone.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.auth.mfa import MFAService
from app.core.security import verify_password
from app.models.user import User
from app.services.auth.mfa_queries import get_enabled_totp


def _mfa_secret(db: Session, user: User) -> str | None:
    row = get_enabled_totp(db, int(user.id))
    if row is None:
        return None
    return MFAService.decrypt_totp_secret(str(row.totp_secret))


def can_reauthenticate(db: Session, user: User) -> bool:
    """Return whether the user has a credential they can re-authenticate with."""
    uses_password = user.auth_type == "local" or bool(user.allow_local_fallback)
    return uses_password or _mfa_secret(db, user) is not None


def verify_reauth(db: Session, user: User, *, password: str | None, mfa_code: str | None) -> bool:
    """True when the password or the TOTP code the caller supplied is valid for ``user``."""
    uses_password = user.auth_type == "local" or bool(user.allow_local_fallback)
    if password and uses_password and verify_password(password, str(user.hashed_password)):
        return True
    if mfa_code:
        secret = _mfa_secret(db, user)
        if secret is not None:
            return MFAService.verify_totp(secret, mfa_code, int(user.id))
    return False
