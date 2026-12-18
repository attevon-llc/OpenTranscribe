"""The profile layer of the privacy gate: consent and restriction of a speaker profile (#1132).

A speaker profile is a named person's averaged voiceprint. This layer decides whether a profile
may be MATCHED (be a candidate for a voice) and whether its averaged embedding may be WRITTEN:

* a profile under restriction (``restricted_at`` set, Art. 18) is kept but never matched or
  updated, whatever the settings say;
* while ``privacy.profile_consent_required`` is on, only a profile whose ``consent_state`` is
  ``granted`` is a candidate; ``unspecified`` and ``withdrawn`` are hidden (not deleted, exactly as
  the file layer hides an ``unspecified`` file under ``privacy.voiceprint_upload_consent_required``);
* while ``privacy.profile_sharing_consent_required`` is on, another user's profile is a candidate
  only when its latest sharing record is a ``profile_sharing`` grant (:func:`sharing_granted_ids`).

With the default settings (both switches off, nothing restricted) every clause here is true: the
layer changes nothing until an administrator or a preset switches it on.

One definition serves batch and live: :func:`profile_consent_clause` is the SQL boolean, and
:func:`allows` is its Python twin for a row already in hand (a test pins the two equal). Both the
batch candidate filter (``PermissionService.get_matchable_profile_ids``, which the live scope uses
too) and the live scope query (``profile_scope_queries.profiles_with_voiceprint``) apply it.

Failure policy, as everywhere in the gate: an unreadable setting reads as "required", an
unreadable profile row denies. The public, ``Decision``-shaped entry points are in ``policy.py``.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from collections.abc import Iterable
from typing import TYPE_CHECKING
from typing import Any

from sqlalchemy import ColumnElement
from sqlalchemy import Integer
from sqlalchemy import Row
from sqlalchemy import and_
from sqlalchemy import any_
from sqlalchemy import literal
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import aliased

from app.core import privacy_defaults as d
from app.db.savepoint import isolated
from app.models.speaker import SpeakerProfile
from app.models.voiceprint_consent_record import VoiceprintConsentRecord
from app.services.privacy.settings_registry import read_privacy_settings

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

GRANTED = "granted"
_P = SpeakerProfile
_R = VoiceprintConsentRecord


def profile_consent_clause(required: bool) -> ColumnElement[bool]:
    """The SQL predicate a speaker profile must satisfy to be matched.

    ``restricted_at IS NULL`` always; plus ``consent_state = 'granted'`` when ``required``. Built
    from the Python flag rather than ``NOT :required OR ...`` so the planner sees a plain
    predicate on the primary-key read it is attached to.
    """
    if required:
        return and_(_P.restricted_at.is_(None), _P.consent_state == GRANTED)
    return _P.restricted_at.is_(None)


def allows(consent_state: str | None, restricted_at: datetime | None, required: bool) -> bool:
    """:func:`profile_consent_clause` for a row already read (any unknown state denies)."""
    if restricted_at is not None:
        return False
    return consent_state == GRANTED if required else True


def _required(db: Session, key: str, organization_id: int | None) -> bool:
    """A consent-required switch, fresh, with the platform's bound; unreadable = required."""
    try:
        value = isolated(db, lambda: read_privacy_settings(db, organization_id).get(key))
    except Exception:
        logger.exception("privacy: could not read %s; treating it as required", key)
        return True
    return bool(value)


def profile_consent_required(db: Session, organization_id: int | None = None) -> bool:
    """``privacy.profile_consent_required``, read fresh; an unreadable setting reads as on."""
    return _required(db, d.PRIVACY_PROFILE_CONSENT_REQUIRED_KEY, organization_id)


def profile_sharing_consent_required(db: Session, organization_id: int | None = None) -> bool:
    """``privacy.profile_sharing_consent_required``, read fresh; unreadable reads as on."""
    return _required(db, d.PRIVACY_PROFILE_SHARING_CONSENT_REQUIRED_KEY, organization_id)


def consented_ids(
    db: Session, profile_ids: Iterable[int], *, organization_id: int | None = None
) -> list[int]:
    """The profiles among ``profile_ids`` that satisfy the layer, in input order.

    One read of the setting and one statement (``id = ANY(array)``, the primary key) however many
    ids are asked about. Any error returns ``[]``: a profile nobody could vouch for is not matched.
    """
    ids = list(dict.fromkeys(profile_ids))
    if not ids:
        return []
    required = profile_consent_required(db, organization_id)
    try:
        passing = set(
            isolated(
                db,
                lambda: (
                    db.execute(
                        select(_P.id).where(
                            _P.id == any_(literal(ids, ARRAY(Integer))),
                            profile_consent_clause(required),
                        )
                    )
                    .scalars()
                    .all()
                ),
            )
        )
    # Fails closed: an unreadable consent matches none of the profiles.
    except Exception:
        logger.exception("privacy: could not read profile consent; matching none of them")
        return []
    return [i for i in ids if i in passing]


def profile_state(db: Session, profile_id: int) -> Row[Any] | None:
    """``(consent_state, restricted_at, organization_id)`` of one profile (primary key), or None."""
    return db.execute(
        select(_P.consent_state, _P.restricted_at, _P.organization_id).where(_P.id == profile_id)
    ).first()


def profile_allowed(db: Session, profile_id: int) -> bool:
    """May this profile be matched and its averaged embedding written? Never raises.

    A profile that no longer exists, or whose row cannot be read, is not allowed.
    """
    try:
        row = isolated(db, lambda: profile_state(db, profile_id))
    # Fails closed: an unreadable consent denies the profile.
    except Exception:
        logger.exception("privacy: could not read the consent of profile %s; denying", profile_id)
        return False
    if row is None:
        logger.warning("privacy: profile %s not found; denying", profile_id)
        return False
    required = profile_consent_required(db, row[2])
    return allows(row[0], row[1], required)


def sharing_granted_ids(db: Session, profile_ids: Collection[int]) -> set[int]:
    """The profiles whose latest sharing-or-withdrawal record is a ``profile_sharing`` grant.

    A withdrawal (any purpose) ends a sharing grant, so a profile whose owner withdrew is not
    shared until a new grant. One statement over ``ix_vcr_profile_recorded``. Any error returns the
    empty set (nothing is vouched for).
    """
    ids = list(dict.fromkeys(profile_ids))
    if not ids:
        return set()
    later = aliased(_R)
    latest_relevant = (
        select(later.id)
        .where(
            later.speaker_profile_id == _R.speaker_profile_id,
            (later.purpose == "profile_sharing") | (later.action == "withdraw"),
        )
        .order_by(later.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    stmt = select(_R.speaker_profile_id).where(
        _R.speaker_profile_id == any_(literal(ids, ARRAY(Integer))),
        _R.action == "grant",
        _R.purpose == "profile_sharing",
        _R.id == latest_relevant,
    )
    try:
        found = isolated(db, lambda: db.execute(stmt).scalars().all())
        return {int(i) for i in found if i is not None}
    # Fails closed: an unreadable sharing consent shares none of the profiles.
    except Exception:
        logger.exception("privacy: could not read sharing consent; sharing none")
        return set()


__all__ = [
    "GRANTED",
    "allows",
    "consented_ids",
    "profile_allowed",
    "profile_consent_clause",
    "profile_consent_required",
    "profile_sharing_consent_required",
    "sharing_granted_ids",
]
