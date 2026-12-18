"""
UUID Helper Utilities for Hybrid ID System

This module provides utilities for the hybrid ID approach:
- Internal: Fast integer IDs for database operations
- External: Secure UUIDs for API exposure

Performance Notes:
- UUID lookups use indexed columns for fast resolution
- Integer IDs used for all internal joins and foreign keys
- UUIDs only exposed in API layer (Pydantic schemas)
"""

from typing import Any
from typing import Protocol
from uuid import UUID

from sqlalchemy.orm import Session

from app.auth.service_accounts import is_service_account_id
from app.core.exceptions import AccessDeniedError
from app.core.exceptions import InvalidInputError
from app.core.exceptions import ResourceNotFoundError
from app.core.tenancy import UNSCOPED
from app.core.tenancy import OrgScope
from app.core.tenancy import _Unscoped
from app.models.collection import Collection
from app.models.media import Comment
from app.models.media import MediaFile
from app.models.prompt import SummaryPrompt
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.models.user import User
from app.models.user_llm_settings import UserLLMSettings
from app.services.access.platform_bypass import PlatformBypass
from app.utils.uuid_parse import parse_uuid_or_none


class UuidKeyed(Protocol):
    """A mapped model with the hybrid-ID pair: internal integer ``id``, external ``uuid``."""

    id: int
    uuid: UUID


def get_by_uuid[T: UuidKeyed](
    db: Session,
    model: type[T],
    uuid: UUID | str,
    error_message: str | None = None,
) -> T:
    """
    Get a database record by UUID.

    Args:
        db: Database session
        model: SQLAlchemy model class
        uuid: UUID to look up (UUID object or string)
        error_message: Custom error message for 404

    Returns:
        Model instance

    Raises:
        DomainError: 404 if not found
    """
    # Convert string to UUID if needed
    if isinstance(uuid, str):
        try:
            uuid = UUID(uuid)
        except ValueError:
            raise InvalidInputError(f"Invalid UUID format: {uuid}") from None

    # Query by UUID
    instance = db.query(model).filter_by(uuid=uuid).first()

    if not instance:
        model_name = model.__name__
        message = error_message or f"{model_name} not found"
        raise ResourceNotFoundError(message)

    return instance


def get_by_uuid_optional[T: UuidKeyed](
    db: Session,
    model: type[T],
    uuid: UUID | str | None,
) -> T | None:
    """
    Get a database record by UUID, returning None if not found.

    Args:
        db: Database session
        model: SQLAlchemy model class
        uuid: UUID to look up (UUID object, string, or None)

    Returns:
        Model instance or None
    """
    if uuid is None:
        return None

    # Convert string to UUID if needed
    if isinstance(uuid, str):
        try:
            uuid = UUID(uuid)
        except ValueError:
            return None

    return db.query(model).filter_by(uuid=uuid).first()


def uuid_to_id[T: UuidKeyed](db: Session, model: type[T], uuid: UUID | str) -> int:
    """
    Convert UUID to internal integer ID.

    Useful for constructing queries with foreign keys.

    Args:
        db: Database session
        model: SQLAlchemy model class
        uuid: UUID to look up

    Returns:
        Integer ID

    Raises:
        DomainError: 404 if not found
    """
    instance = get_by_uuid(db, model, uuid)
    return int(instance.id)


def validate_uuids(uuids: list[str]) -> list[UUID]:
    """
    Validate and convert list of UUID strings.

    Args:
        uuids: List of UUID strings

    Returns:
        List of UUID objects

    Raises:
        DomainError: 400 if any UUID is invalid
    """
    result = []
    for uuid_item in uuids:
        parsed = parse_uuid_or_none(uuid_item)
        if parsed is None:
            raise InvalidInputError(f"Invalid UUID format: {uuid_item}")
        result.append(parsed)
    return result


# Convenience functions for common models
def get_user_by_uuid(db: Session, uuid: UUID | str) -> User:
    """Get user by UUID"""
    return get_by_uuid(db, User, uuid, error_message="User not found")


def get_file_by_uuid(db: Session, uuid: UUID | str) -> MediaFile:
    """Get media file by UUID"""
    return get_by_uuid(db, MediaFile, uuid, error_message="File not found")


def get_speaker_by_uuid(db: Session, uuid: UUID | str) -> Speaker:
    """Get speaker by UUID"""
    return get_by_uuid(db, Speaker, uuid, error_message="Speaker not found")


def get_speaker_profile_by_uuid(db: Session, uuid: UUID | str) -> SpeakerProfile:
    """Get speaker profile by UUID"""
    return get_by_uuid(db, SpeakerProfile, uuid, error_message="Speaker profile not found")


def get_collection_by_uuid(db: Session, uuid: UUID | str) -> Collection:
    """Get collection by UUID"""
    return get_by_uuid(db, Collection, uuid, error_message="Collection not found")


def get_comment_by_uuid(db: Session, uuid: UUID | str) -> Comment:
    """Get comment by UUID"""
    return get_by_uuid(db, Comment, uuid, error_message="Comment not found")


def get_prompt_by_uuid(db: Session, uuid: UUID | str) -> SummaryPrompt:
    """Get summary prompt by UUID"""
    return get_by_uuid(db, SummaryPrompt, uuid, error_message="Prompt not found")


def get_llm_config_by_uuid(db: Session, uuid: UUID | str) -> UserLLMSettings:
    """Get LLM configuration by UUID"""
    return get_by_uuid(db, UserLLMSettings, uuid, error_message="LLM configuration not found")


# Generic ownership gate
def require_resource_owner(
    resource: Any,
    user: User,
    *,
    forbidden_detail: str,
    owner_attr: str = "user_id",
    bypass: PlatformBypass | None = None,
    org_id: int | None = None,
    resource_type: str = "resource",
) -> None:
    """Raise 403 with the caller's detail when ``user`` does not own ``resource``.

    Behavior-preserving consolidation of the copy-pasted ``if resource.user_id !=
    current_user.id: raise AccessDeniedError(...)`` pattern across endpoints.

    Args:
        resource: ORM instance bearing the owner foreign-key attribute.
        user: Current authenticated user.
        forbidden_detail: Exact ``detail`` string for the 403 (per-site message).
        owner_attr: Attribute on ``resource`` holding the owner user id (e.g.
            ``"user_id"`` or ``"owner_id"``).
        bypass: When given, the platform role may pass the gate if
            ``bypass.allows`` for the resource's tenant (``org_id``); omitted means
            no platform bypass at all.
        org_id: The resource's tenant (``organization_id``) for the bypass decision.
        resource_type: Label recorded when a bypass is audited.

    Raises:
        DomainError: 403 ``forbidden_detail`` when the user is neither the
            owner nor (when permitted) the platform role.
    """
    if bypass is not None and bypass.allows(
        org_id=org_id,
        owner_id=getattr(resource, owner_attr, None),
        need="write",
        resource_type=resource_type,
        resource_uuid=str(getattr(resource, "uuid", "")),
    ):
        return
    if getattr(resource, owner_attr) != user.id:
        raise AccessDeniedError(forbidden_detail)


def _resource_in_tenant_scope(resource: Any, organization_id: OrgScope) -> bool:
    """Default-deny tenant-scope check for a resource's ``organization_id``.

    Mirrors ``tenant_scope.context_scope_criterion``: in org context only same-org rows pass; in
    personal scope (``organization_id is None``) only org-less rows pass. The
    ``UNSCOPED`` sentinel means no context was threaded (legacy caller) — no gate
    is applied, preserving pre-cloud behavior. Community-edition invariance:
    callers pass UNSCOPED (or None against org-less rows), so this is always True.
    """
    if isinstance(organization_id, _Unscoped):
        return True
    return getattr(resource, "organization_id", None) == organization_id


# Permission checking helpers
def get_file_by_uuid_with_permission(
    db: Session,
    uuid: UUID | str,
    user_id: int,
    allow_public: bool = False,
    *,
    bypass: PlatformBypass = PlatformBypass.none(),
    organization_id: OrgScope = UNSCOPED,
    min_permission: str = "viewer",
    conceal_inaccessible: bool = True,
) -> MediaFile:
    """
    Get media file by UUID with permission check.

    Loads the row, then lets the platform bypass decide against the ROW'S tenant
    (single-tenant mode only, or a support-access grant), then applies the takedown
    gate, the tenant gate, direct ownership, and shared access via PermissionService
    (direct shares and group shares).

    Args:
        db: Database session
        uuid: File UUID
        user_id: Current user ID
        allow_public: Whether to allow public files
        bypass: The request's platform bypass; evaluated on the loaded file.
        organization_id: Active org id, None for personal, or UNSCOPED (default,
            legacy = no gate). When an org id (or explicit None) is passed,
            cross-scope files are rejected even via the sharing path (default-deny).
        min_permission: Minimum sharing permission level required on the sharing
            path ("viewer", "editor", or "owner"; see
            ``PermissionService.PERMISSION_LEVELS``). Defaults to "viewer",
            preserving prior behavior for read-only call sites. Mutating
            endpoints should pass ``min_permission="editor"``. Does not affect
            direct ownership; a non-viewer level asks the bypass for WRITE access.
        conceal_inaccessible: Defaults to True (issue #1213, owner decision 2026-12-05).
            Answers a file the caller cannot open at all (out of the
            tenant scope, or no ownership and no share) exactly like a missing one,
            404 "File not found", so the route is no existence signal. Pass False only
            where the caller is meant to learn the file exists, and say why at the call. A share below
            ``min_permission`` is still a 403: that caller can already see the file.

    Returns:
        MediaFile instance

    Raises:
        DomainError: 404 if not found, 403 if no permission
    """
    from app.services.access.permission_service import PERMISSION_LEVELS
    from app.services.access.permission_service import PermissionService
    from app.services.files.file_availability import is_unavailable

    file = get_file_by_uuid(db, uuid)

    # Platform bypass, decided against the loaded row's own tenant (incl. quarantined
    # files, for review). Multi-tenant mode: nothing without a support-access grant.
    platform_reached = bypass.allows(
        org_id=file.organization_id,
        owner_id=file.user_id,
        need="read" if min_permission == "viewer" else "write",
        resource_type="media_file",
        resource_uuid=str(file.uuid),
    )

    # Availability (file_availability): a trashed file is 404 for EVERYONE here, the platform
    # role included (only the trash routes reach it, through their own lookup). A quarantined
    # file is 404 on every read surface (detail, stream, download, thumbnail), even for the
    # owner and public-share viewers, unless the platform role reached this row above; an admin
    # it did not reach (multi mode, no grant) is not exempt, or a PUBLIC quarantined file of
    # another tenant would be served by the branch below. 404, not 403: indistinguishable from
    # a missing file. Same rule as the speaker chokepoint.
    if is_unavailable(file, platform_reached=platform_reached):
        raise ResourceNotFoundError("File not found")
    if platform_reached:
        return file

    # Issue #1393, defense in depth: a service account reads only the files it owns. A share
    # row or a public flag reached some other way still grants it nothing (404). One
    # primary-key read, and only on the non-owner path.
    if file.user_id != user_id and is_service_account_id(db, user_id):
        raise ResourceNotFoundError("File not found")

    # Public files are accessible regardless of tenant scope (intentional).
    if allow_public and file.is_public:
        return file

    # Tenant gate: a file outside the active scope is invisible (default-deny).
    # Returning 403 keeps parity with the existing no-permission path.
    if not _resource_in_tenant_scope(file, organization_id):
        raise _file_refusal(conceal_inaccessible)

    # Direct ownership (fast path)
    if file.user_id == user_id:
        return file

    # Check shared access via PermissionService (already in tenant scope above)
    permission = PermissionService.get_file_permission(db, file.id, user_id)
    if permission is not None:
        if PERMISSION_LEVELS[permission] < PERMISSION_LEVELS[min_permission]:
            raise AccessDeniedError(f"Requires {min_permission} permission on this file")
        return file

    raise _file_refusal(conceal_inaccessible)


def _file_refusal(conceal: bool) -> AccessDeniedError | ResourceNotFoundError:
    if conceal:
        return ResourceNotFoundError("File not found")
    return AccessDeniedError("You do not have permission to access this file")


def _refuse_unseen_restricted(db: Session, collection: Collection, user_id: int) -> None:
    """404 a restricted collection the caller holds no permission on (issue #1275).

    Decided BEFORE the platform bypass and before the tenant gate: a restricted collection
    is need-to-know, so neither a support-access grant nor an out-of-scope request may
    learn it exists, and a 403 would be an existence oracle for the organization's
    members. It answers exactly like a missing collection.
    """
    from app.services.media_collections.collection_visibility import collection_is_hidden_from

    if collection_is_hidden_from(db, collection, user_id):
        raise ResourceNotFoundError("Collection not found")


def get_collection_by_uuid_with_permission(
    db: Session,
    uuid: UUID | str,
    user_id: int,
    *,
    bypass: PlatformBypass = PlatformBypass.none(),
    organization_id: OrgScope = UNSCOPED,
) -> Collection:
    """
    Get collection by UUID with permission check.

    The platform bypass is decided against the loaded collection's own tenant, then
    direct ownership, then shared access via PermissionService (direct shares and
    group shares).

    Args:
        db: Database session
        uuid: Collection UUID
        user_id: Current user ID
        bypass: The request's platform bypass; evaluated on the loaded collection.
        organization_id: Active org id, None for personal, or UNSCOPED (default,
            legacy = no gate) so community callers are unaffected.

    Returns:
        Collection instance

    Raises:
        DomainError: 404 if not found, 403 if no permission
    """
    from app.services.access.permission_service import PermissionService

    collection = get_collection_by_uuid(db, uuid)
    _refuse_unseen_restricted(db, collection, user_id)

    if bypass.allows(
        org_id=collection.organization_id,
        owner_id=collection.user_id,
        need="read",
        resource_type="collection",
        resource_uuid=str(collection.uuid),
    ):
        return collection

    # Tenant gate: a collection outside the active scope is invisible (default-deny).
    if not _resource_in_tenant_scope(collection, organization_id):
        raise AccessDeniedError("You do not have permission to access this collection")

    # Direct ownership of a personal collection (fast path). An organization
    # collection is reached through membership of its org (v422), which the
    # PermissionService call resolves — its creator included.
    if collection.organization_id is None and collection.user_id == user_id:
        return collection

    # Check org membership and shared access via PermissionService
    permission = PermissionService.get_collection_permission(db, collection.id, user_id)
    if permission is not None:
        return collection

    raise AccessDeniedError("You do not have permission to access this collection")


# Sharing-aware permission helpers (return permission level)
def get_collection_by_uuid_with_sharing(
    db: Session,
    uuid: UUID | str,
    user_id: int,
    min_permission: str = "viewer",
    *,
    bypass: PlatformBypass = PlatformBypass.none(),
    organization_id: OrgScope = UNSCOPED,
) -> tuple[Collection, str]:
    """
    Get collection by UUID with permission-aware access checking.

    Returns (collection, effective_permission) tuple. A platform bypass that allows
    WRITE on the collection's tenant receives 'owner'; one that allows only READ
    receives 'viewer' (and only when ``min_permission`` is 'viewer').

    Args:
        db: Database session
        uuid: Collection UUID
        user_id: Current user ID
        bypass: The request's platform bypass; evaluated on the loaded collection.
        min_permission: Minimum required permission level
        organization_id: Active org id, None for personal, or UNSCOPED (default,
            legacy = no gate) so community callers are unaffected.

    Returns:
        Tuple of (Collection, effective_permission_string)

    Raises:
        DomainError: 404 if not found, 403 if insufficient permission
    """
    from app.services.access.permission_service import PERMISSION_LEVELS
    from app.services.access.permission_service import PermissionService

    collection = get_collection_by_uuid(db, uuid)
    _refuse_unseen_restricted(db, collection, user_id)

    if bypass.allows(
        org_id=collection.organization_id,
        owner_id=collection.user_id,
        need="write",
        resource_type="collection",
        resource_uuid=str(collection.uuid),
    ):
        return collection, "owner"
    if min_permission == "viewer" and bypass.allows(
        org_id=collection.organization_id,
        owner_id=collection.user_id,
        need="read",
        resource_type="collection",
        resource_uuid=str(collection.uuid),
    ):
        return collection, "viewer"

    # Tenant gate: out-of-scope collections are not authorized (default-deny).
    if not _resource_in_tenant_scope(collection, organization_id):
        raise AccessDeniedError("Not authorized to access this collection")

    # Check permission via PermissionService
    permission = PermissionService.get_collection_permission(db, collection.id, user_id)
    if permission is None:
        raise AccessDeniedError("Not authorized to access this collection")

    if PERMISSION_LEVELS[permission] < PERMISSION_LEVELS[min_permission]:
        raise AccessDeniedError(f"Requires {min_permission} permission on this collection")

    return collection, permission


# Speaker-plane tenant gates
def require_speaker_access(
    db: Session,
    speaker_uuid: UUID | str,
    user: User,
    *,
    organization_id: OrgScope,
    min_permission: str = "viewer",
    forbidden_detail: str = "Not authorized",
    bypass: PlatformBypass = PlatformBypass.none(),
) -> Speaker:
    """Load a speaker the caller may reach in the active tenant, at ``min_permission``.

    A speaker has no ACL of its own: access is the caller's permission on the
    speaker's media file, resolved through ``PermissionService.get_file_permission``
    with the tenant gate applied. The platform ``bypass`` is decided against the
    speaker's file's tenant.

    Raises:
        DomainError: 404 when the speaker does not exist, its file is quarantined,
            or the file belongs to another tenant (existence is not disclosed across
            tenants); 403 when the caller has no access in this tenant or holds a
            lower permission than ``min_permission``.
    """
    from app.services.access.permission_service import PERMISSION_LEVELS
    from app.services.access.permission_service import PermissionService
    from app.services.files.file_availability import is_unavailable

    speaker = get_speaker_by_uuid(db, speaker_uuid)
    media_file = speaker.media_file
    # A speaker's tenant is its file's; the speaker row's own organization_id is never stamped.
    platform_reached = bypass.allows(
        org_id=media_file.organization_id,
        owner_id=media_file.user_id,
        need="read" if min_permission == "viewer" else "write",
        resource_type="speaker",
        resource_uuid=str(speaker.uuid),
    )
    # Trashed: 404 for everyone. Quarantined: 404 unless the platform role reached the row.
    if is_unavailable(media_file, platform_reached=platform_reached):
        raise ResourceNotFoundError("Speaker not found")
    if platform_reached:
        return speaker

    if not _resource_in_tenant_scope(media_file, organization_id):
        raise ResourceNotFoundError("Speaker not found")

    permission = PermissionService.get_file_permission(
        db, int(speaker.media_file_id), user.id, organization_id=organization_id
    )
    if permission is None:
        raise AccessDeniedError(forbidden_detail)
    if PERMISSION_LEVELS[permission] < PERMISSION_LEVELS[min_permission]:
        raise AccessDeniedError(f"Requires {min_permission} permission")
    return speaker


def require_profile_in_scope(
    db: Session,
    profile_uuid: UUID | str,
    user: User,
    *,
    organization_id: OrgScope,
    owner_only: bool = True,
    bypass: PlatformBypass = PlatformBypass.none(),
) -> SpeakerProfile:
    """Load a speaker profile of the active tenant that the caller may use.

    ``owner_only`` requires the caller to own it (edit/delete/avatar); otherwise a
    profile shared with the caller in this tenant also passes (read/link).

    Raises:
        DomainError: 404 when missing or in another tenant; 403 when in-tenant
            but neither owned nor (for ``owner_only=False``) shared with the caller.
    """
    from app.services.access.permission_service import PermissionService

    profile = get_speaker_profile_by_uuid(db, profile_uuid)
    if bypass.allows(
        org_id=profile.organization_id,
        owner_id=profile.user_id,
        need="write" if owner_only else "read",
        resource_type="speaker_profile",
        resource_uuid=str(profile.uuid),
    ):
        return profile
    if not _resource_in_tenant_scope(profile, organization_id):
        raise ResourceNotFoundError("Speaker profile not found")
    if profile.user_id == user.id:
        return profile
    if not owner_only and profile.id in PermissionService.get_accessible_profile_ids(
        db, user.id, organization_id=organization_id
    ):
        return profile
    raise AccessDeniedError("Not authorized to access this profile")
