"""Admin user-management routes."""

import logging
from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import status
from sqlalchemy.orm import Session

from app.api.endpoints.auth import get_current_admin_user
from app.api.endpoints.auth.lifecycle_gates import _get_client_info
from app.auth.roles import ELEVATED_ROLES
from app.auth.user_create import UserCreate
from app.core.exceptions import DomainError
from app.core.role_names import ROLE_SUPER_ADMIN
from app.core.role_names import ROLE_USER
from app.db.base import get_db
from app.models.user import User
from app.schemas.user import AdminUser
from app.schemas.user import User as UserSchema
from app.schemas.user import UserPage
from app.services.accounts.account_security_service import DeletedUser
from app.services.accounts.account_security_service import assert_not_last_super_admin
from app.services.accounts.account_security_service import audit_user_deleted
from app.services.accounts.admin_row_actions import allowed_row_actions
from app.services.accounts.user_queries import list_users_by_name
from app.services.organizations import removed_member_service

# No basicConfig here — this module is imported via the API router before
# configure_logging() runs; a default root handler would double every log line.
logger = logging.getLogger(__name__)

router = APIRouter()


def _validate_user_deletion(user: User, current_user: User) -> None:
    """Validate that a user can be deleted.

    Args:
        user: User to be deleted
        current_user: User performing the deletion

    Raises:
        HTTPException: If user cannot be deleted
    """
    if user.id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete your own account",
        )

    # role is the source of truth: only a super_admin may delete a super_admin.
    if user.role == ROLE_SUPER_ADMIN and current_user.role != ROLE_SUPER_ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot delete a super_admin account",
        )


@router.get("/users", response_model=UserPage)
def get_admin_users(
    limit: int = Query(200, ge=1, le=1000, description="Max users to return"),
    cursor: str | None = Query(None, description="Opaque cursor from the previous next_cursor"),
    q: str | None = Query(
        None,
        max_length=200,
        description="Keep the accounts whose name or email contains this, ignoring case",
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_admin_user),
) -> UserPage:
    """Get users for the admin panel, by name, one keyset page at a time.

    Pass ``next_cursor`` back as ``cursor`` until it is ``null``. ``q`` searches the whole
    directory on the server, so a search is never limited to the pages already loaded.
    """
    try:
        users, next_cursor = list_users_by_name(db, cursor, limit, text_query=(q or "").strip())
        items = [
            AdminUser.model_validate(u, from_attributes=True).model_copy(
                update={"allowed_actions": allowed_row_actions(current_user, u)}
            )
            for u in users
        ]
        return UserPage(items=items, limit=limit, next_cursor=next_cursor)
    except (HTTPException, DomainError):
        # Re-raise deliberate HTTP responses unchanged. The broad handler below turns
        # anything it catches into a 500, which would report a deliberate 401/403/404/422
        # raised inside this block as an internal server error (issue #431).
        raise
    except Exception as e:
        logger.error("Error getting admin users: %s", e, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An internal error occurred. Please try again.",
        ) from e


@router.post("/users", response_model=UserSchema)
def create_admin_user(
    user_data: UserCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_admin_user),
) -> User:
    """Create a new user (admin only)."""
    logger.info(f"Admin creating new user with email: {user_data.email}")

    # Privilege gate: only a super_admin may mint admin/super_admin accounts.
    # Otherwise a regular admin could escalate by creating a super_admin and
    # logging in as it. create_user() derives is_superuser from role.
    requested_role = user_data.role or ROLE_USER
    if requested_role in ELEVATED_ROLES and current_user.role != ROLE_SUPER_ADMIN:
        logger.warning(
            f"Admin {current_user.email} (role={current_user.role}) attempted to "
            f"create a '{requested_role}' user — denied (super_admin required)"
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only a super_admin can create admin or super_admin accounts",
        )

    try:
        from app.api.endpoints.accounts.users import create_user as create_user_func

        # Call the user creation function from the users endpoint
        return create_user_func(user_data=user_data, db=db)
    except (HTTPException, DomainError) as he:
        logger.error(f"HTTP error creating user: {he.detail}")
        raise he
    except Exception as e:
        logger.error("Error creating user: %s", e, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An internal error occurred. Please try again.",
        ) from e


@router.delete(
    "/users/{user_uuid}",
    response_model=dict[str, Any],
    summary="Delete a user and all their data (admin only)",
    responses={
        400: {"description": "An administrator cannot delete their own account."},
        401: {"description": "No valid token."},
        403: {"description": "The caller is not an administrator, or may not delete this role."},
        404: {"description": "No such user."},
        409: {"description": "A legal hold freezes one of the user's files."},
    },
)
def delete_admin_user(
    user_uuid: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_admin_user),
) -> dict[str, Any]:
    """Delete a user and all their data (admin only).

    **Phase boundary (issue #695).** The three cascade helpers that
    ``user_deletion_service.delete_user_account`` runs delete
    ``media_file`` (and every table hanging off it) via **bulk** SQL — one statement,
    no instances loaded, no cascade — which never reaches ``file_cleanup_service``'s
    object-storage/OpenSearch destroy. Left alone, every deleted account's recordings
    stayed in MinIO forever. The fix keeps that bulk delete (it is why
    ``_delete_user_media_files`` exists — see its docstring) but reads the storage plan
    with ``load_account_purge_plans`` **before** the savepoint, and destroys those
    external copies with ``purge_account_external_copies`` **after** ``db.commit()`` —
    with no transaction open, matching ``purge_media_file``'s own phase split. Doing
    that I/O on a live session previously wedged the DB for up to 1h26m
    (``idle in transaction``); doing it inside the savepoint would have meant a slow
    MinIO/OpenSearch round trip holds a lock for the whole cascade.

    Args:
        user_uuid: UUID of the user to delete
        db: Database session
        current_user: Current admin user
        request: The incoming request.

    Returns:
        ``{"message": str, "storage_objects_failed": int}`` — the count is 0 when
        every external object was confirmed gone.

    Raises:
        HTTPException: If user not found or deletion not allowed
    """
    from app.services.access.uuid_helpers import get_user_by_uuid

    logger.info(f"Admin deleting user with UUID: {user_uuid}")

    try:
        user = get_user_by_uuid(db, user_uuid)
        user_id = user.id  # Get internal ID for cascade operations

        # Validate deletion is allowed
        _validate_user_deletion(user, current_user)

        # Defence in depth, and UNREACHABLE as the guards above stand today — kept
        # deliberately, not as a live fix (issue #431). The composition already makes
        # it impossible to delete the last super_admin: deleting one requires BEING
        # one (the 403 above), and you cannot target yourself (the 400 above), so the
        # caller always remains. This fires only if a future change relaxes either of
        # those, which is exactly when nobody would be looking. It lives here rather
        # than in _validate_user_deletion because that helper takes no Session.
        assert_not_last_super_admin(db, user, ROLE_USER)

        # Capture what the audit record needs before the row is gone: after the commit
        # the ORM object is expired, so reading user.email would re-query a deleted row.
        deleted_snapshot = DeletedUser.of(user)
        client_ip, user_agent = _get_client_info(request)

        # The held-file refusal (before any pass, issue #689), the purge plan, the
        # savepoint-wrapped passes, the commit and the external purge. A non-empty
        # residual_errors becomes a PARTIAL audit outcome + ERROR log, never swallowed.
        removal = removed_member_service.remove_account(db, user, current_user)
        residual_errors = removal.residual_errors

        # This endpoint destroys a user, their files and their transcripts irreversibly
        # and recorded NOTHING — while its twin, DELETE /api/users/{uuid}, performs the
        # identical deletion through these same three helpers and does audit it. Emitted
        # after the commit, matching that twin, so a failed delete leaves no record of a
        # deletion that did not happen. FedRAMP AU-2/AU-12, GDPR Art. 30(2)(d).
        if removal.entry is not None:
            # Scheduled, not deleted: the ledger's gdpr.erasure.scheduled event is the record.
            return {
                "message": "User removed; personal files are erased after the grace period",
                "storage_objects_failed": 0,
                "scheduled_for": removal.entry.scheduled_for.isoformat()
                if removal.entry.scheduled_for
                else None,
                "ledger_uuid": str(removal.entry.uuid),
            }
        audit_user_deleted(deleted_snapshot, current_user, client_ip, user_agent, residual_errors)

        logger.info(f"User deletion completed successfully: {user_id}")
        return {
            "message": "User deleted successfully",
            "storage_objects_failed": len(residual_errors),
        }

    except (HTTPException, DomainError):
        raise
    except Exception as e:
        logger.exception(f"User deletion failed, all changes rolled back: {e}")
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="User deletion failed",
        ) from e
