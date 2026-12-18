"""Who may act on a speaker profile's privacy state (issue #1132).

The profile's owner, an administrator of the profile's organization, or the platform role where
it reaches (``PlatformBypass``; a support-access grant is refused by the routes before this runs).
Anyone else gets exactly the answer a missing profile gets: a 404, never a 403, so the route is
not an existence oracle (``api/CLAUDE.md``, 404 concealment).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.core.exceptions import ResourceNotFoundError
from app.services.access.uuid_helpers import _resource_in_tenant_scope
from app.services.access.uuid_helpers import get_speaker_profile_by_uuid

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.orm import Session

    from app.models.speaker import SpeakerProfile
    from app.services.access.request_context import RequestContext

NOT_FOUND = "Speaker profile not found"


def require_manageable_profile(
    db: Session, profile_uuid: UUID | str, ctx: RequestContext
) -> SpeakerProfile:
    """The profile, when the caller may manage its consent, restriction and deletion.

    Raises:
        ResourceNotFoundError: Unknown, or not the caller's to manage (indistinguishable).
    """
    profile = get_speaker_profile_by_uuid(db, profile_uuid)
    if int(profile.user_id) == int(ctx.user.id) and _resource_in_tenant_scope(profile, ctx.org_id):
        return profile
    if (
        ctx.is_org_admin
        and ctx.org_id is not None
        and profile.organization_id is not None
        and int(profile.organization_id) == int(ctx.org_id)
    ):
        return profile
    if ctx.bypass.allows(
        org_id=profile.organization_id,
        owner_id=int(profile.user_id),
        need="write",
        resource_type="speaker_profile",
        resource_uuid=str(profile.uuid),
    ):
        return profile
    raise ResourceNotFoundError(NOT_FOUND)
