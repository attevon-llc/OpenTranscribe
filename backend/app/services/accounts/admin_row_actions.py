"""Which admin actions the user table offers on one account row.

The admin user list sends this per row (``allowed_actions``) so the table renders what the
server allows instead of keeping its own copy of the gates. Each line names the route that
enforces it; those routes stay the authority and refuse a request this would not offer.
"""

from __future__ import annotations

from app.auth.service_accounts import is_service_account
from app.auth.utils import local_fallback_permitted_for
from app.auth.utils import local_password_allowed
from app.core.role_names import ROLE_SUPER_ADMIN
from app.models.user import User
from app.schemas.user import AdminRowAction


def outranks_viewer(target: User, viewer: User) -> bool:
    """Whether a viewer who is not super_admin is looking at a super_admin ``target``.

    Lock, session termination, account edits and delete refuse that in the route itself
    (``admin_accounts._targets_a_super_admin_without_authority``, ``users_admin_edit``,
    ``admin._validate_user_deletion``): a plain admin must not lock out or remove the
    deployment's super_admins (issue #867 finding (e)). Those checks stay inline in the
    handlers on purpose: the platform access matrix finds a role test only in the handler's
    own module, so moving them here would hide them from it.
    """
    return str(target.role) == ROLE_SUPER_ADMIN and str(viewer.role) != ROLE_SUPER_ADMIN


def allowed_row_actions(viewer: User, target: User) -> list[AdminRowAction]:
    """The actions ``viewer`` may take on ``target``'s row, in table order.

    The viewer's own row offers none: the table shows it as "current user", and the server
    refuses a self role change and a self delete. Unlock and file recovery are admin-tier
    with no target restriction, so they are not listed.
    """
    if int(viewer.id) == int(target.id):
        return []
    super_admin = str(viewer.role) == ROLE_SUPER_ADMIN
    outranked = outranks_viewer(target, viewer)
    service = is_service_account(target)
    fallback_flag = bool(target.allow_local_fallback)
    password_ok, _ = local_password_allowed(str(target.auth_type), fallback_flag)
    gates: list[tuple[AdminRowAction, bool]] = [
        # PUT /admin/users/{uuid}/role: super_admin only; a service account has no role.
        ("change_role", super_admin and not service),
        # PUT /users/{uuid}: super_admin only; enabling needs pki/oidc
        # (assert_local_fallback_settable), disabling is always accepted.
        (
            "toggle_local_fallback",
            super_admin and (local_fallback_permitted_for(str(target.auth_type)) or fallback_flag),
        ),
        ("reset_password", password_ok and not outranked),
        ("lock", bool(target.is_active) and not outranked),
        ("force_logout", not outranked),
        # MFA reset and identity linking are super_admin only; a service account has neither,
        # and a super_admin target is local-only by design.
        ("reset_mfa", super_admin and not service),
        ("link_identity", super_admin and not service and str(target.role) != ROLE_SUPER_ADMIN),
        ("edit_expiration", not outranked),
        ("delete", not outranked),
    ]
    return [action for action, allowed in gates if allowed]
