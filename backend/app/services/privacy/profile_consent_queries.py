"""SQL behind ``profile_consent_gate``: which profiles pass the consent layer (issue #1132, L1).

The repository layer of the profile layer: helpers take the session first, never commit and never
catch (the gate reads them inside a savepoint and denies on any error). Plans are pinned by
``tests/unit/privacy/test_privacy_sql_plans.py``.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import TYPE_CHECKING
from typing import Any

from sqlalchemy import ColumnElement
from sqlalchemy import Integer
from sqlalchemy import Row
from sqlalchemy import any_
from sqlalchemy import literal
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import aliased

from app.models.speaker import SpeakerProfile
from app.models.voiceprint_consent_record import VoiceprintConsentRecord

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

_P = SpeakerProfile
_R = VoiceprintConsentRecord


def passing_profile_ids(
    db: Session, profile_ids: Collection[int], consent_clause: ColumnElement[bool]
) -> list[int]:
    """The ids among ``profile_ids`` whose row satisfies ``consent_clause``: one statement.

    ``id = ANY(array)`` on the primary key, whatever the number of ids.
    """
    return list(
        db.execute(
            select(_P.id).where(
                _P.id == any_(literal(list(profile_ids), ARRAY(Integer))), consent_clause
            )
        )
        .scalars()
        .all()
    )


def profile_state(db: Session, profile_id: int) -> Row[Any] | None:
    """``(consent_state, restricted_at, organization_id)`` of one profile (primary key), or None."""
    return db.execute(
        select(_P.consent_state, _P.restricted_at, _P.organization_id).where(_P.id == profile_id)
    ).first()


def sharing_granted_profile_ids(db: Session, profile_ids: Collection[int]) -> list[int | None]:
    """The profiles whose latest sharing-or-withdrawal record is a ``profile_sharing`` grant.

    A withdrawal (any purpose) ends a sharing grant. One statement over ``ix_vcr_profile_recorded``.
    """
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
    return list(
        db.execute(
            select(_R.speaker_profile_id).where(
                _R.speaker_profile_id == any_(literal(list(profile_ids), ARRAY(Integer))),
                _R.action == "grant",
                _R.purpose == "profile_sharing",
                _R.id == latest_relevant,
            )
        )
        .scalars()
        .all()
    )
