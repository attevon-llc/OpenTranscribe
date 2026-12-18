"""The one write path for content-access and governance audit events (issue #1277).

Every emit site (file view, stream URL, download, export, collection membership, visibility,
holds) calls :func:`record_content_event`, so the rules below exist once:

* **Tenant scope comes from the RESOURCE**, never the actor. ``organization_id`` is the
  resource's org and ``tenant_scope`` is ``org`` or ``personal``; ``build_org_scope_clause``
  uses it so a member's own-file event is never readable by their org admins.
  ``target_user_id`` is the resource owner when that is not the actor, so "who looked at
  Alice's files" is one filter.
* **High-volume events are opt-in.** ``content.file.view``, ``content.media.access``,
  ``content.export`` and ``content.speaker_profile.view`` are recorded only when the ``audit.content_access`` capability AND the
  super_admin ``audit.content_access.enabled`` setting (default off) are both true.
  Governance events (membership, visibility, holds, and a transcript edit on a held file) are
  always recorded: they are low volume and the features require them. They go through
  :func:`stage_content_event` into the transactional outbox (``services/audit_outbox``, v459),
  in the same transaction as the change, and so are never lost to a sink outage.
* **View-class events are de-duplicated** (``content.file.view`` and a ``stream_url`` media
  access): once per ``(event, actor, resource, surface)`` per ``CONTENT_AUDIT_DEDUP_SECONDS``,
  with ``SET NX EX`` in Redis. **Redis being unavailable means the event is written**: the
  failure mode is more audit, never less. Downloads and exports are never de-duplicated; each is
  a distinct copy leaving the system.
* **Never in an event:** transcript text, filenames, titles, collection names or hold reasons.
  ``details`` carries ids, kinds, counts and formats only (``test_content_audit_events`` pins it).
* **:func:`record_content_event` never raises.** An audit failure must not fail the request it
  describes. :func:`stage_content_event` raises: its row is part of the change's transaction.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING
from typing import Any

from redis.exceptions import RedisError

from app.auth.audit import audit_logger
from app.auth.audit_events import TENANT_SCOPE_ORG
from app.auth.audit_events import TENANT_SCOPE_PERSONAL
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.core.capabilities import capability_enabled
from app.core.constants.audit import AUDIT_CONTENT_ACCESS_DEFAULT
from app.core.constants.audit import AUDIT_CONTENT_ACCESS_SETTING_KEY
from app.core.constants.audit import CONTENT_AUDIT_DEDUP_SECONDS
from app.services.audit import audit_outbox
from app.services.audit.content_audit_queries import file_by_uuid

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.core.request_scope import RequestScope
    from app.models.user import User
    from app.services.access.platform_bypass import PlatformBypass


logger = logging.getLogger(__name__)

CONTENT_ACCESS_CAPABILITY = "audit.content_access"

#: Recorded only while content auditing is on (capability AND setting).
GATED_EVENTS = frozenset(
    {
        AuditEventType.CONTENT_FILE_VIEW,
        AuditEventType.CONTENT_MEDIA_ACCESS,
        AuditEventType.CONTENT_EXPORT,
        AuditEventType.CONTENT_SPEAKER_PROFILE_VIEW,
    }
)

#: ``details.kind`` of a ``content.media.access`` event. A stream URL is collapsed within the
#: window (a player re-requests one constantly); the two download kinds never are, since each
#: is a copy of the media leaving.
KIND_STREAM_URL = "stream_url"
KIND_PLAYBACK_SESSION = "playback_session"
KIND_DOWNLOAD_PREPARE = "download_prepare"
KIND_DOWNLOAD_STREAM = "download_stream"
_DEDUP_MEDIA_KINDS = frozenset({KIND_STREAM_URL, KIND_PLAYBACK_SESSION})

#: Most file uuids a membership event lists; the count is always exact.
MAX_MEMBERSHIP_UUIDS = 100


@dataclass(frozen=True)
class AuditedResource:
    """What an event is about, reduced to the three facts an audit record may keep."""

    resource_type: str
    uuid: str
    organization_id: int | None
    owner_user_id: int | None

    @classmethod
    def of(cls, resource_type: str, row: Any) -> AuditedResource:
        """From any row with ``uuid``, ``organization_id`` and an owner/creator ``user_id``."""
        org = getattr(row, "organization_id", None)
        owner = getattr(row, "user_id", None)
        return cls(
            resource_type=resource_type,
            uuid=str(row.uuid),
            organization_id=int(org) if org is not None else None,
            owner_user_id=int(owner) if owner is not None else None,
        )

    @classmethod
    def file(cls, row: Any) -> AuditedResource:
        """Describe a media file as an audited resource."""
        return cls.of("media_file", row)

    @classmethod
    def speaker_profile(cls, row: Any) -> AuditedResource:
        """A speaker profile: its organization and owner stamp the event, never its name."""
        return cls.of("speaker_profile", row)

    @classmethod
    def collection(cls, row: Any) -> AuditedResource:
        """Describe a collection as an audited resource."""
        return cls.of("collection", row)

    @classmethod
    def conversation(cls, row: Any) -> AuditedResource:
        """Describe a conversation as an audited resource."""
        return cls.of("conversation", row)


def content_audit_enabled(db: Session, request: RequestScope | None = None) -> bool:
    """True when the view / media-access / export events are being recorded.

    Both gates must be open: the deployment's ``audit.content_access`` capability (a derived
    deployment's resolver may withhold it) and the super_admin setting, which defaults to
    OFF so a deployment opts in from the admin UI with no environment variable.
    """
    from app.services.system.system_settings_service import get_setting_bool

    if not capability_enabled(CONTENT_ACCESS_CAPABILITY, request):
        return False
    return get_setting_bool(db, AUDIT_CONTENT_ACCESS_SETTING_KEY, AUDIT_CONTENT_ACCESS_DEFAULT)


def _dedup_key(event: AuditEventType, actor_id: int, resource_uuid: str, surface: str) -> str:
    raw = f"{event.value}|{actor_id}|{resource_uuid}|{surface}"
    return f"audit:dedup:{hashlib.sha256(raw.encode()).hexdigest()}"


def _already_recorded(
    event: AuditEventType, actor_id: int, resource_uuid: str, surface: str
) -> bool:
    """True when an identical view-class event was written inside the window.

    ``SET NX EX`` claims the window atomically; the loser of the race (or a later repeat)
    sees it taken. Any Redis failure answers False: write the event.
    """
    try:
        from app.core.redis import get_probe_redis

        claimed = get_probe_redis().set(
            _dedup_key(event, actor_id, resource_uuid, surface),
            "1",
            nx=True,
            ex=CONTENT_AUDIT_DEDUP_SECONDS,
        )
        return not claimed
    except RedisError as exc:
        logger.warning(
            "content-audit de-dup unavailable, writing the event: %s", exc, exc_info=True
        )
        return False


def _is_view_class(event: AuditEventType, details: dict[str, Any]) -> bool:
    if event in (AuditEventType.CONTENT_FILE_VIEW, AuditEventType.CONTENT_SPEAKER_PROFILE_VIEW):
        return True
    return (
        event is AuditEventType.CONTENT_MEDIA_ACCESS and details.get("kind") in _DEDUP_MEDIA_KINDS
    )


def record_content_event(
    db: Session,
    request: RequestScope | None,
    *,
    event: AuditEventType,
    actor: User,
    resource: AuditedResource,
    details: dict[str, Any] | None = None,
    dedup: bool = True,
    bypass: PlatformBypass | None = None,
) -> bool:
    """Write one content or governance audit event; return whether it was written.

    Args:
        db: A session, used only to read the ``audit.content_access`` setting.
        request: The HTTP request, for the client address and user agent (None is allowed).
        event: The event type. Members of :data:`GATED_EVENTS` are dropped while content
            auditing is off; every other type is always recorded.
        actor: Who did it.
        resource: What it was done to; its organization decides ``organization_id`` and
            ``tenant_scope``.
        details: Ids, kinds, counts and formats. Never names, titles, text or reasons.
        dedup: Collapse a repeat view-class event inside ``CONTENT_AUDIT_DEDUP_SECONDS``.
            Ignored for downloads, exports and every governance event.
        bypass: The request's platform bypass; under a support-access grant its uuid is
            recorded as ``details.grant_uuid`` so a tenant can tell staff access from its own.
    """
    try:
        body = dict(details or {})
        if event in GATED_EVENTS and not content_audit_enabled(db, request):
            return False
        if dedup and _is_view_class(event, body):
            surface = str(body.get("surface") or body.get("kind") or "")
            if _already_recorded(event, int(actor.id), resource.uuid, surface):
                return False
        audit_logger.log(**_event_kwargs(request, event, actor, resource, body, bypass))
        return True
    # Never raises by contract (an audit write must not fail the request); False means the event was not recorded.
    except Exception:
        logger.warning("content-audit write failed (request unaffected)", exc_info=True)
        return False


def _event_kwargs(
    request: RequestScope | None,
    event: AuditEventType,
    actor: User,
    resource: AuditedResource,
    details: dict[str, Any],
    bypass: PlatformBypass | None,
) -> dict[str, Any]:
    """``AuditLogger.log`` keyword arguments for one content or governance event."""
    body = dict(details)
    if bypass is not None and bypass.grant is not None:
        body["grant_uuid"] = bypass.grant.uuid

    from app.middleware.audit import get_request_context

    ctx = get_request_context(request) if request is not None else {}
    owner = resource.owner_user_id
    return {
        "event_type": event,
        "outcome": AuditOutcome.SUCCESS,
        "user_id": int(actor.id),
        "username": str(actor.email),
        "source_ip": ctx.get("source_ip"),
        "user_agent": ctx.get("user_agent"),
        "organization_id": resource.organization_id,
        "target_user_id": owner if owner is not None and owner != actor.id else None,
        "resource_type": resource.resource_type,
        "resource_uuid": resource.uuid,
        "tenant_scope": (
            TENANT_SCOPE_ORG if resource.organization_id is not None else TENANT_SCOPE_PERSONAL
        ),
        "details": body,
    }


def stage_content_event(
    db: Session,
    request: RequestScope | None,
    *,
    event: AuditEventType,
    actor: User,
    resource: AuditedResource,
    details: dict[str, Any] | None = None,
    bypass: PlatformBypass | None = None,
) -> bool:
    """Stage a governance event in ``db``'s transaction (the outbox, v459, issue #1329).

    Call it BEFORE the commit of the change the event describes: the event row commits or rolls
    back with it, and :func:`app.services.audit.audit_outbox.deliver_staged` (after the commit) or the
    relay delivers it to the sink. Unlike :func:`record_content_event` it RAISES on failure, as
    any other write of that transaction would: a change whose record cannot be kept does not
    commit. Governance events only: never gated, never de-duplicated.

    Returns:
        Whether an event was staged (False only while audit logging is off).
    """
    if event in GATED_EVENTS:
        raise ValueError(f"{event.value} is an opt-in content event, not a governance event")
    kwargs = _event_kwargs(request, event, actor, resource, dict(details or {}), bypass)
    return audit_outbox.stage(db, **kwargs) is not None


def record_file_event(
    db: Session,
    request: RequestScope | None,
    *,
    event: AuditEventType,
    actor: User,
    file: Any,
    details: dict[str, Any] | None = None,
    dedup: bool = True,
    bypass: PlatformBypass | None = None,
) -> bool:
    """:func:`record_content_event` for a media file, given its row or its uuid.

    A uuid is resolved to the row only AFTER the opt-in gate, so a deployment with content
    auditing off pays no extra query on the file page. ``file`` is typed ``Any`` because both
    a ``MediaFile`` and a uuid (``str`` / ``UUID``) are legitimate.
    """
    try:
        if event in GATED_EVENTS and not content_audit_enabled(db, request):
            return False
        row = file
        if not hasattr(file, "organization_id"):
            row = file_by_uuid(db, str(file))
            if row is None:
                return False
        return record_content_event(
            db,
            request,
            event=event,
            actor=actor,
            resource=AuditedResource.file(row),
            details=details,
            dedup=dedup,
            bypass=bypass,
        )
    # Never raises by contract (an audit write must not fail the request); False means the event was not recorded.
    except Exception:
        logger.warning("content-audit write failed (request unaffected)", exc_info=True)
        return False
