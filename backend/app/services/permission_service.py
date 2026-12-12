"""Central permission checking service for shared resources.

All access control decisions for collections and files route through this
service. It supports a three-level permission hierarchy (viewer < editor < owner)
and resolves access via direct ownership, direct user shares, and group shares.
"""

import logging

from sqlalchemy import ColumnElement
from sqlalchemy import Subquery
from sqlalchemy.orm import Session

from app.core.exceptions import AccessDeniedError
from app.core.tenancy import UNSCOPED
from app.core.tenancy import OrgScope
from app.core.tenancy import _Unscoped
from app.services import permission_queries as q

# The tenant predicate and the tenant file-id statement are SQL, so they live in
# ``permission_queries``; most callers know them as this module's names.
from app.services.permission_queries import file_ids_in_scope as file_ids_in_scope
from app.services.permission_queries import org_scope_pred as org_scope_pred

logger = logging.getLogger(__name__)

# Permission hierarchy (higher number = more access)
PERMISSION_LEVELS = {"viewer": 1, "editor": 2, "owner": 3}
PERMISSION_NAMES = {1: "viewer", 2: "editor", 3: "owner"}


class PermissionService:
    """Centralized permission checking for collections and files."""

    @staticmethod
    def collection_tenant_pred(user_id: int, organization_id: int | None) -> ColumnElement[bool]:
        """The collections that are the caller's own in one tenant (issue #1051).

        In an organization that is every collection of the organization — they
        are shared by the org; in the personal workspace it is the caller's own
        personal collections. Explicitly shared collections are not included.
        """
        return q.collection_tenant_pred(user_id, organization_id)

    @staticmethod
    def get_collection_permission(
        db: Session,
        collection_id: int,
        user_id: int,
        *,
        organization_id: OrgScope = UNSCOPED,
    ) -> str | None:
        """Get highest permission level for user on a collection.

        Decided by ``collection_visibility.collection_permission``, the one statement
        for it: an organization collection through membership of its org ('owner' for
        the creator or an org admin, 'editor' for every other member, v422), a personal
        collection through ownership, and either through a direct or group share.

        Returns highest of all matching permissions, or None if no access.

        ``organization_id`` is a default-deny tenant gate (int = that org, None =
        personal/org-less, ``UNSCOPED`` = no gate / legacy): a collection outside
        the active scope resolves to None even via the sharing path.
        """
        tenant = q.collection_tenant(db, collection_id)
        if tenant is None:
            return None
        # Tenant gate: out-of-scope collections are invisible to the sharing resolver.
        if not isinstance(organization_id, _Unscoped) and tenant[0] != organization_id:
            return None
        from app.services.collection_visibility import collection_permission

        return collection_permission(db, collection_id, user_id)

    @staticmethod
    def get_file_permission(
        db: Session,
        file_id: int,
        user_id: int,
        *,
        organization_id: OrgScope = UNSCOPED,
    ) -> str | None:
        """Get highest permission for user on a file.

        Checks:
        1. Direct ownership (file.user_id == user_id) -> 'owner'
        2. File is in a shared collection that user has access to
        3. File is in an organization collection the user is a member of and may see
           -> 'viewer' (read route only; see ``collection_visibility``)

        Returns highest permission, or None if no access.

        ``organization_id`` is a default-deny tenant gate: an int restricts to
        that org, ``None`` restricts to org-less (personal) files, and the
        ``UNSCOPED`` sentinel (default) applies no gate (legacy caller). A file
        outside the active scope resolves to None even via the sharing path, so
        cross-org shared files never leak. Community-edition invariance: callers
        pass UNSCOPED, so behavior is unchanged.
        """
        # Check direct ownership first (project user_id + organization_id, not full ORM object)
        owner_row = q.file_owner_and_org(db, file_id)
        if owner_row is None:
            return None
        # Tenant gate: out-of-scope files are invisible to the sharing resolver too.
        if not isinstance(organization_id, _Unscoped) and owner_row[1] != organization_id:
            return None
        if owner_row[0] == user_id:
            return "owner"

        # Check if file is in any collection shared with user
        max_perm = q.best_share_rank_on_file(db, file_id, user_id)
        if max_perm > 0:
            if q.owner_pending_removal(db, owner_row[0]):
                return None
            return PERMISSION_NAMES[max_perm]

        # A member of an organization collection they may see reads the files in it.
        if q.file_readable_via_org_collection(db, file_id, user_id):
            return "viewer"
        return None

    @staticmethod
    def check_file_access(
        db: Session,
        file_id: int,
        user_id: int,
        min_permission: str = "viewer",
        *,
        organization_id: OrgScope = UNSCOPED,
    ) -> str:
        """Check user has minimum permission on file, raise 403 if not.

        Returns the user's effective permission level. ``organization_id`` is the
        same default-deny tenant gate as ``get_file_permission`` (UNSCOPED = none).

        Raises:
            AccessDeniedError: 403 if user lacks the required permission.
        """
        permission = PermissionService.get_file_permission(
            db, file_id, user_id, organization_id=organization_id
        )
        if permission is None:
            raise AccessDeniedError("Not authorized to access this file")

        if PERMISSION_LEVELS[permission] < PERMISSION_LEVELS[min_permission]:
            raise AccessDeniedError(f"Requires {min_permission} permission on this file")
        return permission

    @staticmethod
    def get_accessible_file_ids_subquery(
        db: Session, user_id: int, *, organization_id: OrgScope = UNSCOPED
    ) -> Subquery:
        """Return a subquery of file IDs the user can access.

        Union of:
        - Files owned by user
        - Files in collections shared with user (directly or via groups)
        - Files in organization collections the user is a member of and may see

        ``organization_id`` is a default-deny tenant gate applied to BOTH
        branches: an int restricts to same-org files; ``None`` (personal)
        restricts to org-less files (so an org-shared file never surfaces in a
        personal listing); the ``UNSCOPED`` sentinel (default) applies no gate
        (legacy caller). Community-edition invariance: callers pass UNSCOPED and
        files are org-less, so behavior is unchanged.
        """
        return q.accessible_file_ids_subquery(user_id, organization_id)

    @staticmethod
    def get_accessible_collection_ids(db: Session, user_id: int) -> list[tuple[int, str]]:
        """Get all collections the user can access with their permission level.

        Returns list of (collection_id, permission) tuples: the caller's personal
        collections, every collection of each organization they belong to (v422,
        see ``collection_visibility``), and explicit shares. Not
        tenant-gated — callers apply their own tenant predicate.
        """
        from app.services.collection_visibility import collection_permission_ranks

        return list(collection_permission_ranks(db, user_id).items())

    @staticmethod
    def get_users_with_file_access(db: Session, file_id: int) -> list[int]:
        """Get all user IDs who have access to a file (for notifications).

        Returns list of user IDs including:
        - File owner
        - Users with direct share on collections containing this file
        - Users in groups with share on collections containing this file
        """
        owner = q.file_owner_and_org(db, file_id)
        if owner is None:
            return []

        user_ids = {owner[0]}
        for target_type, target_user_id, target_group_id in q.file_share_targets(db, file_id):
            if target_type == "user" and target_user_id:
                user_ids.add(target_user_id)
            elif target_type == "group" and target_group_id:
                user_ids |= q.group_member_user_ids(db, [target_group_id])

        return list(user_ids)

    @staticmethod
    def get_accessible_profile_ids(
        db: Session, user_id: int, *, organization_id: OrgScope
    ) -> set[int]:
        """Return profile IDs the user can access (own + shared via collections).

        Union of:
        - Profiles owned by the user
        - Profiles linked to speakers in files in collections shared with the user

        ``organization_id`` is REQUIRED (#1027) because this set is handed to the
        profile kNN as ``accessible_profile_ids``, which then drops its ``user_id``
        term: without a gate here the SQL layer would admit another tenant's profile
        and only the OpenSearch org clause would stand between it and the caller. An
        int keeps only that org's profiles, ``None`` (personal) only org-less ones,
        on BOTH branches — the collection-share join included. ``UNSCOPED`` is for
        an ownership/ACL check that deliberately spans scopes, and must be spelled
        out by the caller.
        """
        owned = q.owned_profile_ids(db, user_id, organization_id)
        return owned | q.shared_profile_ids(db, user_id, organization_id)

    @staticmethod
    def get_matchable_profile_ids(
        db: Session, user_id: int, *, organization_id: OrgScope
    ) -> set[int]:
        """Profiles ``user_id`` may MATCH a voiceprint against (privacy policy, #1280).

        ``get_accessible_profile_ids`` answers "which profiles may this person see": names
        and avatars are user assertions and stay visible. This answers the narrower
        question the kNN needs, "whose voiceprints may this person's audio be compared to".
        It drops every profile the caller does not own whose owner scope has voiceprints
        switched off, or whose ``share`` consent hook says no (restrict-only: sharing a
        collection never widens what the owner's own policy forbids). The caller's own
        profiles always stay; their own policy is enforced at the entry gates.

        The profile layer (#1132) applies to every profile, the caller's own included: a profile
        under restriction, or one without a granted consent while
        ``privacy.profile_consent_required`` is on, is not matched. It is the one place the batch
        matcher, retroactive matching, suggestions and the live session scope take their
        candidates from, so the layer cannot differ between them.

        Every voiceprint-matching call site uses this and not the access set; handing the
        access set to the kNN is how a shared profile of an opted-out owner would match.
        """
        from app.services.privacy.policy import filter_consented_profiles
        from app.services.privacy.policy import filter_shareable_profiles

        accessible = PermissionService.get_accessible_profile_ids(
            db, user_id, organization_id=organization_id
        )
        shareable = filter_shareable_profiles(db, user_id, accessible)
        return set(
            filter_consented_profiles(
                db,
                shareable,
                organization_id=organization_id if isinstance(organization_id, int) else None,
            )
        )

    @staticmethod
    def get_accessible_profile_ids_for_file(db: Session, user_id: int, file_id: int) -> set[int]:
        """``get_matchable_profile_ids`` in the tenant scope of the file being matched.

        The pipeline's speaker matching runs for one file, and its tenant is that
        FILE's ``organization_id`` — read from the row, never from caller state — the
        same rule ``SpeakerMatchingService`` applies to its own kNN clauses. It is the
        matching variant by definition, so shared profiles the owner's privacy policy
        withholds are already removed.
        """
        return PermissionService.get_matchable_profile_ids(
            db, user_id, organization_id=q.file_organization_id(db, file_id)
        )

    @staticmethod
    def get_accessible_profile_ids_with_source(
        db: Session, user_id: int, *, organization_id: OrgScope
    ) -> list[tuple[int, bool]]:
        """Return (profile_id, is_own) tuples for accessible profiles.

        Used by API endpoints to label shared vs owned profiles. ``organization_id``
        is REQUIRED and gates both branches exactly as in
        :meth:`get_accessible_profile_ids` (int = that org, ``None`` = org-less
        profiles only, ``UNSCOPED`` = no gate).
        """
        owned_ids = q.owned_profile_ids(db, user_id, organization_id)
        shared_ids = q.shared_profile_ids(db, user_id, organization_id)

        result = [(pid, True) for pid in owned_ids]
        result.extend((pid, False) for pid in shared_ids - owned_ids)
        return result
