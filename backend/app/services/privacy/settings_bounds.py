"""The platform seam over the privacy-policy settings (issue #1132, plan 5.4).

A derived deployment may bound what an administrator can choose: a maximum retention, a minimum,
or a value forced outright, per organization. Core ships no bounds (the community resolver returns
``None``); the hosted edition registers a resolver at activation through
``set_privacy_settings_bounds_resolver``, the same shape as ``policy.set_privacy_ceiling_resolver``.

What the registry does with a bound (``settings_registry``): a read clamps to it, a write or a preset
outside it is refused with 409 ``bound_by_platform``, and ``GET /admin/privacy-policy`` reports it.

Failure policy: a resolver that raises, or returns the wrong shape, is logged and read as **the most
restrictive known value for the switches that restrict** (``privacy.*_consent_required`` forced on)
and as no bound for everything else. A consent requirement cannot be lifted by an outage; a
retention cannot be shortened by one either.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

#: A setting value: a switch, a number or a choice.
SettingValue = bool | int | str

#: The reason reported for a bound the seam applied because the resolver failed.
RESOLVER_FAILED_REASON = "platform_bounds_unavailable"


@dataclass(frozen=True)
class SettingBound:
    """The platform's limit on one key. ``None`` fields impose nothing.

    Attributes:
        minimum: Smallest number allowed (a number setting).
        maximum: Largest number allowed (a number setting).
        forced: The only value allowed, any kind.
        reason: A short code the admin screen shows (never free text from a person).
    """

    minimum: int | None = None
    maximum: int | None = None
    forced: SettingValue | None = None
    reason: str = ""


@dataclass(frozen=True)
class PrivacySettingsBounds:
    """Bounds keyed by ``SystemSettings`` key; a key with no entry is unbounded."""

    by_key: Mapping[str, SettingBound] = field(default_factory=dict)


#: ``(db, organization_id) -> bounds``. ``organization_id`` is None for the instance or a
#: personal scope. The session is borrowed read-only.
PrivacySettingsBoundsResolver = Callable[["Session", int | None], PrivacySettingsBounds | None]


def _community_bounds_resolver(db: Session, organization_id: int | None) -> None:
    return None


_resolver: PrivacySettingsBoundsResolver = _community_bounds_resolver


def set_privacy_settings_bounds_resolver(resolver: PrivacySettingsBoundsResolver) -> None:
    """Replace the community resolver (registered by an extension at activation)."""
    global _resolver
    logger.info("Privacy settings bounds resolver overridden (extension)")
    _resolver = resolver


def reset_privacy_settings_bounds_resolver() -> None:
    """Restore the community resolver, which bounds nothing (primarily for tests)."""
    global _resolver
    _resolver = _community_bounds_resolver


def resolve_bounds(
    db: Session, organization_id: int | None, *, restricting_keys: Iterable[str]
) -> PrivacySettingsBounds:
    """The bounds in force, never raising.

    Args:
        db: Session the resolver may read with.
        organization_id: The organization asked about; None for the instance.
        restricting_keys: The switches that restrict when on; forced on if the resolver fails.

    Returns:
        The resolver's bounds, an empty set when it has no opinion, or the fail-closed set.
    """
    try:
        bounds = _resolver(db, organization_id)
    except Exception:
        logger.exception("privacy settings bounds resolver failed; forcing consent requirements")
        return _fail_closed(restricting_keys)
    if bounds is None:
        return PrivacySettingsBounds()
    if not isinstance(bounds, PrivacySettingsBounds) or not all(
        isinstance(b, SettingBound) for b in bounds.by_key.values()
    ):
        logger.error(
            "privacy settings bounds resolver returned %r; forcing consent requirements",
            type(bounds).__name__,
        )
        return _fail_closed(restricting_keys)
    return bounds


def _fail_closed(restricting_keys: Iterable[str]) -> PrivacySettingsBounds:
    return PrivacySettingsBounds(
        by_key={
            key: SettingBound(forced=True, reason=RESOLVER_FAILED_REASON)
            for key in restricting_keys
        }
    )
