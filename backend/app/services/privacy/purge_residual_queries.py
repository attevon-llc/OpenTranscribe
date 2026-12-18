"""SQL of the residual verification of a voiceprint purge (#1280).

The repository layer of :mod:`app.services.privacy.purge_residual`: one count per store of the
scope's relational voiceprint data, which a purge leaves at 0. Takes the session first and never
commits. Plan: ``tests/unit/privacy/test_purge_queries_plans.py``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from typing import Any

from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy import select

from app.models.speaker import Speaker
from app.models.speaker import SpeakerCluster
from app.models.speaker import SpeakerClusterMember
from app.models.speaker import SpeakerMatch
from app.models.speaker import SpeakerProfile
from app.models.speaker_identity_event import SpeakerIdentityEvent
from app.services.privacy.purge_voiceprints_queries import matches_touching
from app.utils.speaker_identity_source import MACHINE_IDENTITY_SOURCES
from app.utils.speaker_name_rules import EMBEDDING_SUGGESTION_SOURCES

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.services.privacy.purge_scope import PurgeScope


def _count(db: Session, statement: Any) -> int:
    return int(db.execute(statement).scalar_one() or 0)


def voiceprint_residual_counts(db: Session, scope: PurgeScope) -> dict[str, int]:
    """What the relational stores of ``scope`` still hold of a voiceprint purge's targets."""
    in_scope = select(Speaker.id).where(*scope.speaker_filters())
    unpromoted = select(SpeakerCluster.id).where(SpeakerCluster.promoted_to_profile_id.is_(None))
    counts: dict[str, int] = {}
    counts["speaker_identities_machine"] = _count(
        db,
        select(func.count())
        .select_from(Speaker)
        .where(
            *scope.speaker_filters(),
            Speaker.identity_source.in_(sorted(MACHINE_IDENTITY_SOURCES)),
        ),
    )
    # The record of how a machine identity came to be (it names the profile or speaker the
    # voice matched): on a machine identity, or left over on a row with no identity at all.
    counts["speaker_identity_provenance"] = _count(
        db,
        select(func.count())
        .select_from(Speaker)
        .where(
            *scope.speaker_filters(),
            or_(
                Speaker.identity_source.in_(sorted(MACHINE_IDENTITY_SOURCES)),
                Speaker.identity_source.is_(None),
            ),
            or_(
                Speaker.identity_source_at.isnot(None),
                Speaker.identity_source_user_id.isnot(None),
                Speaker.identity_source_detail.isnot(None),
            ),
        ),
    )
    counts["voiceprint_suggestion_details"] = _count(
        db,
        select(func.count())
        .select_from(Speaker)
        .where(
            *scope.speaker_filters(),
            Speaker.suggestion_detail["origin"].astext.in_(sorted(EMBEDDING_SUGGESTION_SOURCES)),
        ),
    )
    # The history of what a voiceprint wrote (#1336) goes with what it wrote.
    counts["voiceprint_identity_history"] = _count(
        db,
        select(func.count())
        .select_from(SpeakerIdentityEvent)
        .where(
            SpeakerIdentityEvent.voiceprint.is_(True),
            SpeakerIdentityEvent.speaker_id.in_(in_scope),
        ),
    )
    counts["voiceprint_suggestions"] = _count(
        db,
        select(func.count())
        .select_from(Speaker)
        .where(
            *scope.speaker_filters(),
            Speaker.suggestion_source.in_(sorted(EMBEDDING_SUGGESTION_SOURCES)),
        ),
    )
    counts["speaker_matches"] = _count(
        db,
        select(func.count())
        .select_from(SpeakerMatch)
        .where(SpeakerMatch.id.in_(matches_touching(in_scope))),
    )
    counts["unpromoted_cluster_members"] = _count(
        db,
        select(func.count())
        .select_from(SpeakerClusterMember)
        .where(
            SpeakerClusterMember.speaker_id.in_(in_scope),
            SpeakerClusterMember.cluster_id.in_(unpromoted),
        ),
    ) + _count(
        db,
        select(func.count())
        .select_from(Speaker)
        .where(*scope.speaker_filters(), Speaker.cluster_id.in_(unpromoted)),
    )
    counts["profiles_with_embeddings"] = _count(
        db,
        select(func.count())
        .select_from(SpeakerProfile)
        .where(
            *scope.sql_filters(SpeakerProfile),
            or_(
                SpeakerProfile.embedding_count > 0,
                SpeakerProfile.last_embedding_update.isnot(None),
            ),
        ),
    )
    return counts
