"""The super-admin allowlist of private-network media hosts, and the policy it feeds.

Media sources are fetched server-side with the user's credentials, so a private, loopback or
unresolvable address is refused by default (``utils/url_validation``). An internal MediaCMS
server is a legitimate deployment, so a super administrator can list the exact origins
(scheme, host and port) that are allowed to be private. The cloud-metadata carve-out in
``url_validation`` is never lifted by it.

The policy is enforced here, at the point of use, on both paths that reach a source:
``assert_source_address_reachable`` when a user stores an address, and ``pin_media_url``
before every outbound MediaCMS request. The request schemas only check the address's shape,
and ``utils/media_origin`` pins with whatever ``allow_private`` this module resolved.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from sqlalchemy.exc import SQLAlchemyError

from app.core.exceptions import UnprocessableInputError
from app.schemas.media_source import normalise_source_address
from app.services.system import settings_cache
from app.services.system.system_settings_service import set_setting
from app.utils.media_origin import pin_media_target
from app.utils.media_origin import same_source_origin
from app.utils.url_validation import is_safe_url

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.utils.url_validation import PinnedTarget

logger = logging.getLogger(__name__)

SETTING_KEY = "media_sources.private_hosts"
MAX_HOSTS = 200

#: The 422 text for a refused address. The ``media_source_private_host`` code lets the SPA show
#: the translated explanation; the wording is identical for a private and an unresolvable name
#: on purpose, so this endpoint cannot be used to tell which internal names exist.
PRIVATE_HOST_REFUSED = (
    "media_source_private_host: This address is not publicly reachable (it is private, "
    "loopback or does not resolve). A super administrator can allow it under "
    "Settings > Media Sources > Private media hosts."
)


def get_private_hosts(db: Session) -> list[str]:
    """The stored allowlist (normalised ``scheme://host[:port]`` strings)."""
    raw = settings_cache.cached_get(db, SETTING_KEY)
    if not raw:
        return []
    try:
        hosts = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        logger.warning("Ignoring unreadable %s value", SETTING_KEY)
        return []
    return [h for h in hosts if isinstance(h, str)] if isinstance(hosts, list) else []


def _listed(db: Session, address_or_url: str) -> bool:
    parsed = urlparse(address_or_url)
    candidate = (
        f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else address_or_url
    )
    return any(same_source_origin(listed, candidate) for listed in get_private_hosts(db))


def is_private_host_allowed(address_or_url: str, db: Session | None = None) -> bool:
    """True when the origin of ``address_or_url`` is on the allowlist.

    Opens its own session when ``db`` is None (the provider fetch path holds none). A database
    error reads as "not listed", so an unreadable allowlist fails closed.
    """
    try:
        if db is not None:
            return _listed(db, address_or_url)
        from app.db.base import SessionLocal

        session = SessionLocal()
        try:
            return _listed(session, address_or_url)
        finally:
            session.close()
    except SQLAlchemyError:
        logger.warning(
            "Private media host allowlist unreadable; treating %r as public-only", address_or_url
        )
        return False


def assert_source_address_reachable(db: Session, address: str) -> None:
    """Refuse a stored media source address that must not be fetched server-side.

    This value is **not** inert configuration: it becomes an allowed host for MediaCMS
    ingestion which the server then fetches with the user's credentials, so a private
    address would be a non-blind SSRF oracle for any authenticated user. Safety is judged by
    ``utils/url_validation``, which resolves the name and inspects every address it answers
    with; a listed origin lifts the private-address block for that exact origin only.

    Args:
        db: Database session the allowlist is read through.
        address: A ``scheme://host[:port]`` value from ``normalise_source_address``.

    Raises:
        UnprocessableInputError: 422 with ``PRIVATE_HOST_REFUSED``.
    """
    safe, reason = is_safe_url(address)
    if not safe and is_private_host_allowed(address, db):
        safe, reason = is_safe_url(address, allow_private=True)
    if not safe:
        # The reason distinguishes "private address" from "cannot resolve", which would
        # turn this endpoint into a network scanner. Logged, never returned.
        logger.warning("Blocked media source hostname %r: %s", address, reason)
        raise UnprocessableInputError(PRIVATE_HOST_REFUSED)


def pin_media_url(url: str, *, purpose: str) -> PinnedTarget:
    """Pin *url* for one outbound MediaCMS request under the private-host policy.

    See ``utils/media_origin.pin_media_target`` for the pinning contract the caller must keep.

    Raises:
        InvalidInputError: 400 when the address may not be dialled.
    """
    return pin_media_target(url, purpose=purpose, allow_private=is_private_host_allowed(url))


def set_private_hosts(db: Session, addresses: list[str]) -> list[str]:
    """Validate, de-duplicate and store the allowlist; returns what was stored.

    Raises:
        ValueError: if an address is malformed or the list is too long.
    """
    normalised: list[str] = []
    for address in addresses:
        if not address.strip():
            continue
        value = normalise_source_address(address)
        if value not in normalised:
            normalised.append(value)
    if len(normalised) > MAX_HOSTS:
        raise ValueError(f"At most {MAX_HOSTS} private hosts can be listed")
    set_setting(
        db,
        SETTING_KEY,
        json.dumps(normalised),
        "Private-network media hosts a super administrator has allowed (scheme://host[:port])",
    )
    return normalised
