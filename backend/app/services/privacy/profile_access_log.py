"""The access log of speaker profiles: who viewed one (issue #1132, requirement R10).

A speaker profile is a person's voice identity, so reading it is auditable like reading a file.
The view event ``content.speaker_profile.view`` goes through :func:`content_audit.record_content_event`
and so inherits its rules: opt-in (``audit.content_access.enabled``, default off), deduplicated per
``(actor, resource, surface)`` inside the window, org-stamped from the RESOURCE, and never raising
into the request it describes. A list read records ONE event with the exact count and at most
:data:`MAX_LISTED_UUIDS` uuids. Never in an event: the profile's name, description or avatar.

Deleting a profile (``speaker_profile.delete``) is a governance event, always recorded, and is
written by :mod:`app.services.privacy.profile_lifecycle` with the change itself.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.auth.audit_events import AuditEventType
from app.services.audit.content_audit import AuditedResource
from app.services.audit.content_audit import record_content_event

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.orm import Session

    from app.core.request_scope import RequestScope
    from app.models.speaker import SpeakerProfile
    from app.models.user import User
    from app.services.access.platform_bypass import PlatformBypass

#: Most profile uuids a list event names; the count is always exact.
MAX_LISTED_UUIDS = 100

SURFACE_LIST = "list"
SURFACE_OCCURRENCES = "occurrences"
SURFACE_CONSENT = "consent"


def record_profile_view(
    db: Session,
    request: RequestScope | None,
    *,
    actor: User,
    profile: SpeakerProfile,
    surface: str,
    bypass: PlatformBypass | None = None,
) -> bool:
    """Record that ``actor`` read one profile through ``surface``. Returns whether it was written."""
    return record_content_event(
        db,
        request,
        event=AuditEventType.CONTENT_SPEAKER_PROFILE_VIEW,
        actor=actor,
        resource=AuditedResource.speaker_profile(profile),
        details={"surface": surface},
        bypass=bypass,
    )


def record_profile_list_view(
    db: Session,
    request: RequestScope | None,
    *,
    actor: User,
    organization_id: int | None,
    profile_uuids: Sequence[str],
    bypass: PlatformBypass | None = None,
) -> bool:
    """Record that ``actor`` listed the profiles of a tenant: one event, never one per profile.

    The resource is the actor's own profile list in the tenant (``speaker_profile_list``,
    keyed by the actor's uuid), because no single profile is the subject of a list.
    """
    resource = AuditedResource(
        resource_type="speaker_profile_list",
        uuid=str(actor.uuid),
        organization_id=organization_id,
        owner_user_id=None,
    )
    return record_content_event(
        db,
        request,
        event=AuditEventType.CONTENT_SPEAKER_PROFILE_VIEW,
        actor=actor,
        resource=resource,
        details={
            "surface": SURFACE_LIST,
            "count": len(profile_uuids),
            "profile_uuids": [str(u) for u in profile_uuids[:MAX_LISTED_UUIDS]],
        },
        bypass=bypass,
    )
