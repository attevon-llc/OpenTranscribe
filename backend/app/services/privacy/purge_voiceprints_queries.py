"""SQL of the voiceprint purge's relational half (#1280).

The repository layer of :mod:`app.services.privacy.purge_voiceprints`.

Every function takes the session first and never commits: the purge commits once, at the end, so
nothing it deleted is visible half-done. An id list is bound as ONE array (``id = ANY(:ids)``,
https://www.postgresql.org/docs/17/functions-comparisons.html#FUNCTIONS-COMPARISON-ANY-SOME-ARRAY)
instead of a ``IN (...)`` list cut into 5,000-id chunks, so the number of statements does not
depend on the size of the scope. Plans: ``tests/unit/privacy/test_purge_voiceprints_plans.py``;
statement counts: ``test_purge_voiceprints_statement_count.py``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING
from typing import Any
from typing import cast

from sqlalchemy import ARRAY
from sqlalchemy import Integer
from sqlalchemy import and_
from sqlalchemy import any_
from sqlalchemy import delete
from sqlalchemy import exists
from sqlalchemy import func
from sqlalchemy import literal
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.orm import aliased

from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerCluster
from app.models.speaker import SpeakerClusterMember
from app.models.speaker import SpeakerMatch
from app.models.speaker import SpeakerProfile
from app.services.speakers.speaker_identity_history import record_bulk_identity_events
from app.services.speakers.speaker_suggestion_values import cleared_suggestion_values
from app.utils.speaker_identity_history import ORIGIN_PURGE
from app.utils.speaker_identity_source import MACHINE_IDENTITY_SOURCES
from app.utils.speaker_identity_source import VOICEPRINT
from app.utils.speaker_identity_source import VOICEPRINT_LINK
from app.utils.speaker_identity_source import cleared_provenance_values
from app.utils.speaker_name_rules import EMBEDDING_SUGGESTION_SOURCES

if TYPE_CHECKING:
    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

    from app.services.privacy.purge_scope import PurgeScope

#: The origin records of the history rows a purge appends (#1336): no values, only what happened.
_PURGE_DETAIL_REVERTED = {"origin": ORIGIN_PURGE, "reverted": "identity"}
_PURGE_DETAIL_UNLINKED = {"origin": ORIGIN_PURGE, "reverted": "link"}
_PURGE_DETAIL_SUGGESTION = {"origin": ORIGIN_PURGE, "reverted": "suggestion"}


def _rowcount(db: Session, statement: Any) -> int:
    return int(cast("CursorResult[Any]", db.execute(statement)).rowcount or 0)


def _in(column: Any, ids: Iterable[int]) -> Any:
    """``column = ANY(array of ids)``: one bind parameter whatever the length of ``ids``."""
    return column == any_(literal(sorted(set(ids)), ARRAY(Integer)))


def _voice_suggestion() -> Any:
    return Speaker.suggestion_source.in_(sorted(EMBEDDING_SUGGESTION_SOURCES))


def scope_speaker_ids(scope: PurgeScope) -> Any:
    """Every in-scope speaker id, as a subquery."""
    return select(Speaker.id).where(*scope.speaker_filters())


def matches_touching(in_scope: Any) -> Any:
    """``speaker_match`` ids with EITHER side in ``in_scope``, as a UNION of two index probes.

    ``OR (speaker1_id IN (subquery), speaker2_id IN (subquery))`` cannot be pulled up into a
    semi-join: the planner runs a SubPlan per arm per row. Each arm of a UNION is its own
    semi-join (issue #1337, V1).
    """
    return (
        select(SpeakerMatch.id)
        .where(SpeakerMatch.speaker1_id.in_(in_scope))
        .union(select(SpeakerMatch.id).where(SpeakerMatch.speaker2_id.in_(in_scope)))
    )


def not_in_scope(scope: PurgeScope, speaker_id_column: Any) -> Any:
    """``speaker_id_column`` names a speaker OUTSIDE ``scope``, as an anti-join.

    ``NOT EXISTS`` rather than ``NOT IN (SELECT ...)``: Postgres evaluates the latter as a
    hashed SubPlan that spills to a per-row rescan once the subquery exceeds ``work_mem``, which
    is quadratic past about a million speakers (the first 5,000-cluster chunk did not finish in
    ten minutes at 4 MB). An anti-join stays linear.
    """
    inner = aliased(Speaker)
    if scope.kind == "profile":
        from app.services.privacy.purge_profile_scope import speaker_clauses

        return ~exists(
            select(1)
            .select_from(inner)
            .where(inner.id == speaker_id_column, *speaker_clauses(scope, inner))
        )
    return ~exists(
        select(1)
        .select_from(inner)
        .join(MediaFile, MediaFile.id == inner.media_file_id)
        .where(inner.id == speaker_id_column, *scope.sql_filters(MediaFile))
    )


# --- What the scope holds -----------------------------------------------------------------


def speaker_uuids_in_scope(db: Session, scope: PurgeScope) -> list[str]:
    """Uuids of every in-scope speaker (their voiceprint documents go)."""
    return [str(r[0]) for r in db.execute(select(Speaker.uuid).where(*scope.speaker_filters()))]


def speaker_ids_in_scope(db: Session, scope: PurgeScope) -> list[int]:
    """Ids of every in-scope speaker, ascending."""
    return sorted(int(r[0]) for r in db.execute(scope_speaker_ids(scope)))


def profile_ids_and_uuids_in_scope(db: Session, scope: PurgeScope) -> list[tuple[int, str]]:
    """``(id, uuid)`` of every in-scope profile."""
    return [
        (int(r[0]), str(r[1]))
        for r in db.execute(
            select(SpeakerProfile.id, SpeakerProfile.uuid).where(*scope.sql_filters(SpeakerProfile))
        )
    ]


def profile_ids_keeping_protected_voice(db: Session, scope: PurgeScope) -> list[int]:
    """Tenant profiles that still hold a voiceprint of a held or quarantined file."""
    from app.services.privacy.purge_file_guard import profile_keeps_protected_voice

    return sorted(
        int(r[0])
        for r in db.execute(
            select(SpeakerProfile.id).where(
                *scope.tenant_filters(SpeakerProfile), profile_keeps_protected_voice()
            )
        )
    )


def profile_ids_linked_to_scope_speakers(db: Session, scope: PurgeScope) -> list[int]:
    """Profiles an in-scope speaker is linked to, ascending."""
    return sorted(
        int(r[0])
        for r in db.execute(
            select(Speaker.profile_id)
            .where(*scope.speaker_filters(), Speaker.profile_id.isnot(None))
            .distinct()
        )
    )


# --- Identities and suggestions -----------------------------------------------------------


def machine_identity_counts(db: Session, scope: PurgeScope) -> tuple[int, int, int, int]:
    """What the identity revert is about to clear, counted before it runs.

    Returns:
        ``(with_suggestion, provenance_cleared, suggestion_details_cleared, links_removed)``.
        ``links_removed`` counts only links that still pointed at a profile: a deleted profile
        already set ``profile_id`` NULL (``ON DELETE SET NULL``), leaving a marker with nothing
        to remove.
    """
    machine = (
        *scope.speaker_filters(),
        Speaker.identity_source.in_(sorted(MACHINE_IDENTITY_SOURCES)),
    )

    def count(*clauses: Any) -> int:
        return int(
            db.execute(select(func.count()).select_from(Speaker).where(*clauses)).scalar_one()
        )

    return (
        count(*machine, _voice_suggestion()),
        count(
            *machine,
            or_(
                Speaker.identity_source_at.isnot(None),
                Speaker.identity_source_user_id.isnot(None),
                Speaker.identity_source_detail.isnot(None),
            ),
        ),
        count(*machine, _voice_suggestion(), Speaker.suggestion_detail.isnot(None)),
        count(
            *scope.speaker_filters(),
            Speaker.identity_source == VOICEPRINT_LINK,
            Speaker.profile_id.isnot(None),
        ),
    )


def revert_voiceprint_identities(db: Session, scope: PurgeScope) -> list[int]:
    """Step 1: a name and link a voiceprint wrote revert to an unnamed, unlinked speaker.

    The identity's provenance and the voice suggestion that went with it are cleared in the same
    statement; an LLM suggestion is not voice data and stays.
    """
    reverted = [
        int(row[0])
        for row in db.execute(
            update(Speaker)
            .where(*scope.speaker_filters(), Speaker.identity_source == VOICEPRINT)
            .values(
                display_name=None,
                profile_id=None,
                verified=False,
                **cleared_provenance_values(),
                **cleared_suggestion_values(_voice_suggestion()),
            )
            .returning(Speaker.id)
            .execution_options(synchronize_session=False)
        )
    ]
    record_bulk_identity_events(
        db, reverted, kind="purge", user_id=None, detail=_PURGE_DETAIL_REVERTED
    )
    return reverted


def unlink_voiceprint_links(db: Session, scope: PurgeScope) -> list[int]:
    """Step 2: a link a voiceprint added to a person's own name goes, with its suggestion.

    The match that added the link is voice data too: its suggestion and confidence go, the
    person's own name and verification stay.
    """
    unlinked = [
        int(row[0])
        for row in db.execute(
            update(Speaker)
            .where(*scope.speaker_filters(), Speaker.identity_source == VOICEPRINT_LINK)
            .values(
                profile_id=None,
                **cleared_provenance_values(),
                **cleared_suggestion_values(_voice_suggestion()),
            )
            .returning(Speaker.id)
            .execution_options(synchronize_session=False)
        )
    ]
    record_bulk_identity_events(
        db, unlinked, kind="purge", user_id=None, detail=_PURGE_DETAIL_UNLINKED
    )
    return unlinked


def count_remaining_suggestion_details(db: Session, scope: PurgeScope) -> int:
    """Voiceprint suggestion details still on an in-scope speaker, whoever verified it."""
    return int(
        db.execute(
            select(func.count())
            .select_from(Speaker)
            .where(
                *scope.speaker_filters(), _voice_suggestion(), Speaker.suggestion_detail.isnot(None)
            )
        ).scalar_one()
    )


def clear_remaining_suggestions(
    db: Session, scope: PurgeScope, *, already_recorded: Iterable[int]
) -> list[int]:
    """Clear every voiceprint suggestion left (the four suggestion columns only).

    History rows are appended for the speakers it cleared except ``already_recorded`` (the ones
    steps 1 and 2 reverted, whose rows say so).

    A verified speaker's NAME is the person's and is not touched, but the suggestion, its
    confidence and its detail are a voice comparison.
    """
    cleared = [
        int(row[0])
        for row in db.execute(
            update(Speaker)
            .where(*scope.speaker_filters(), _voice_suggestion())
            .values(**cleared_suggestion_values())
            .returning(Speaker.id)
            .execution_options(synchronize_session=False)
        )
    ]
    record_bulk_identity_events(
        db,
        set(cleared) - set(already_recorded),
        kind="purge",
        user_id=None,
        detail=_PURGE_DETAIL_SUGGESTION,
    )
    return cleared


# --- Promoted clusters --------------------------------------------------------------------


def _promoted() -> Any:
    return select(SpeakerCluster.id).where(SpeakerCluster.promoted_to_profile_id.isnot(None))


def promoted_clusters_of_speakers(db: Session, speaker_ids: Iterable[int]) -> set[int]:
    """Promoted clusters ``speaker.cluster_id`` of any of ``speaker_ids`` points at."""
    return {
        int(r[0])
        for r in db.execute(
            select(Speaker.cluster_id).where(
                _in(Speaker.id, speaker_ids),
                Speaker.cluster_id.isnot(None),
                Speaker.cluster_id.in_(_promoted()),
            )
        )
    }


def delete_promoted_memberships(db: Session, speaker_ids: Iterable[int]) -> list[int]:
    """Delete the speakers' promoted-cluster membership rows; the cluster id of each row gone."""
    return [
        int(r[0])
        for r in db.execute(
            delete(SpeakerClusterMember)
            .where(
                _in(SpeakerClusterMember.speaker_id, speaker_ids),
                SpeakerClusterMember.cluster_id.in_(_promoted()),
            )
            .returning(SpeakerClusterMember.cluster_id)
        ).all()
    ]


def unlink_speakers_from_promoted_clusters(db: Session, speaker_ids: Iterable[int]) -> None:
    """Clear ``speaker.cluster_id`` where it points at a promoted cluster."""
    db.execute(
        update(Speaker)
        .where(_in(Speaker.id, speaker_ids), Speaker.cluster_id.in_(_promoted()))
        .values(cluster_id=None)
        .execution_options(synchronize_session=False)
    )


def _member_count_now() -> Any:
    return (
        select(func.count())
        .select_from(SpeakerClusterMember)
        .where(SpeakerClusterMember.cluster_id == SpeakerCluster.id)
        .scalar_subquery()
    )


def recount_clusters(db: Session, cluster_ids: Iterable[int]) -> None:
    """Set ``member_count`` of each cluster to its membership rows."""
    db.execute(
        update(SpeakerCluster)
        .where(_in(SpeakerCluster.id, cluster_ids))
        .values(member_count=_member_count_now())
        .execution_options(synchronize_session=False)
    )


def cluster_summaries(
    db: Session, cluster_ids: Iterable[int]
) -> list[tuple[int, str, int, int | None]]:
    """``(id, uuid, member_count, promoted_to_profile_id)`` per cluster."""
    return [
        (int(r[0]), str(r[1]), int(r[2] or 0), int(r[3]) if r[3] is not None else None)
        for r in db.execute(
            select(
                SpeakerCluster.id,
                SpeakerCluster.uuid,
                SpeakerCluster.member_count,
                SpeakerCluster.promoted_to_profile_id,
            ).where(_in(SpeakerCluster.id, cluster_ids))
        )
    ]


def cluster_owner_ids(db: Session, cluster_ids: Iterable[int]) -> dict[int, int]:
    """``{cluster id: owner user id}``."""
    return {
        int(r[0]): int(r[1])
        for r in db.execute(
            select(SpeakerCluster.id, SpeakerCluster.user_id).where(
                _in(SpeakerCluster.id, cluster_ids)
            )
        )
    }


def delete_clusters(db: Session, cluster_ids: Iterable[int]) -> int:
    """Delete the cluster rows; how many went."""
    return _rowcount(db, delete(SpeakerCluster).where(_in(SpeakerCluster.id, cluster_ids)))


def cluster_uuids_promoted_to(db: Session, profile_ids: Iterable[int]) -> list[str]:
    """Uuids of the clusters promoted to any of these profiles."""
    return [
        str(r[0])
        for r in db.execute(
            select(SpeakerCluster.uuid).where(
                _in(SpeakerCluster.promoted_to_profile_id, profile_ids)
            )
        )
    ]


# --- Unpromoted clusters ------------------------------------------------------------------


def unpromoted_cluster_candidates(db: Session, scope: PurgeScope) -> set[int]:
    """Unpromoted clusters holding an in-scope speaker, plus memberless ones stamped to the scope."""
    in_scope = scope_speaker_ids(scope)
    unpromoted = SpeakerCluster.promoted_to_profile_id.is_(None)
    holding = select(SpeakerCluster.id).where(
        unpromoted,
        or_(
            SpeakerCluster.id.in_(
                select(SpeakerClusterMember.cluster_id).where(
                    SpeakerClusterMember.speaker_id.in_(in_scope)
                )
            ),
            SpeakerCluster.id.in_(
                select(Speaker.cluster_id).where(
                    Speaker.id.in_(in_scope), Speaker.cluster_id.isnot(None)
                )
            ),
        ),
    )
    memberless = select(SpeakerCluster.id).where(
        unpromoted,
        *scope.sql_filters(SpeakerCluster),
        ~exists().where(SpeakerClusterMember.cluster_id == SpeakerCluster.id),
        ~exists().where(Speaker.cluster_id == SpeakerCluster.id),
    )
    return {int(r[0]) for r in db.execute(holding)} | {int(r[0]) for r in db.execute(memberless)}


def clusters_with_outside_speakers(
    db: Session, scope: PurgeScope, cluster_ids: Iterable[int]
) -> set[int]:
    """The clusters among ``cluster_ids`` that also hold a speaker of another scope."""
    by_membership = select(SpeakerClusterMember.cluster_id).where(
        _in(SpeakerClusterMember.cluster_id, cluster_ids),
        not_in_scope(scope, SpeakerClusterMember.speaker_id),
    )
    by_column = select(Speaker.cluster_id).where(
        _in(Speaker.cluster_id, cluster_ids), not_in_scope(scope, Speaker.id)
    )
    return {int(r[0]) for r in db.execute(by_membership)} | {
        int(r[0]) for r in db.execute(by_column)
    }


def cluster_uuids(db: Session, cluster_ids: Iterable[int]) -> list[str]:
    """Uuids of the clusters."""
    return [
        str(r[0])
        for r in db.execute(select(SpeakerCluster.uuid).where(_in(SpeakerCluster.id, cluster_ids)))
    ]


def cluster_uuids_and_owners(db: Session, cluster_ids: Iterable[int]) -> list[tuple[str, int]]:
    """``(uuid, owner user id)`` per cluster."""
    return [
        (str(r[0]), int(r[1]))
        for r in db.execute(
            select(SpeakerCluster.uuid, SpeakerCluster.user_id).where(
                _in(SpeakerCluster.id, cluster_ids)
            )
        )
    ]


def owners_of_cluster_uuids(db: Session, cluster_uuids_: list[str]) -> set[int]:
    """Owner user ids of the clusters with these uuids."""
    return {
        int(r[0])
        for r in db.execute(
            select(SpeakerCluster.user_id).where(SpeakerCluster.uuid.in_(cluster_uuids_))
        )
    }


def delete_cluster_members(db: Session, cluster_ids: Iterable[int]) -> int:
    """Delete every membership row of the clusters; how many went."""
    return _rowcount(
        db, delete(SpeakerClusterMember).where(_in(SpeakerClusterMember.cluster_id, cluster_ids))
    )


def unlink_speakers_from_clusters(db: Session, cluster_ids: Iterable[int]) -> int:
    """Clear ``speaker.cluster_id`` for every speaker of the clusters; how many changed."""
    return _rowcount(
        db,
        update(Speaker)
        .where(_in(Speaker.cluster_id, cluster_ids))
        .values(cluster_id=None)
        .execution_options(synchronize_session=False),
    )


def delete_in_scope_members(db: Session, scope: PurgeScope, cluster_ids: Iterable[int]) -> int:
    """Delete only the in-scope speakers' membership rows of the clusters; how many went."""
    return _rowcount(
        db,
        delete(SpeakerClusterMember).where(
            _in(SpeakerClusterMember.cluster_id, cluster_ids),
            SpeakerClusterMember.speaker_id.in_(scope_speaker_ids(scope)),
        ),
    )


def unlink_in_scope_speakers(db: Session, scope: PurgeScope, cluster_ids: Iterable[int]) -> int:
    """Clear ``cluster_id`` of the in-scope speakers of the clusters; how many changed."""
    return _rowcount(
        db,
        update(Speaker)
        .where(_in(Speaker.cluster_id, cluster_ids), Speaker.id.in_(scope_speaker_ids(scope)))
        .values(cluster_id=None)
        .execution_options(synchronize_session=False),
    )


# --- Matches and profiles -----------------------------------------------------------------


def delete_matches_inside_scope(db: Session, scope: PurgeScope) -> int:
    """Delete ``speaker_match`` rows with BOTH sides in scope; how many went."""
    in_scope = scope_speaker_ids(scope)
    both = and_(SpeakerMatch.speaker1_id.in_(in_scope), SpeakerMatch.speaker2_id.in_(in_scope))
    return _rowcount(
        db, delete(SpeakerMatch).where(both).execution_options(synchronize_session=False)
    )


def delete_matches_touching_scope(db: Session, scope: PurgeScope) -> int:
    """Delete ``speaker_match`` rows with EITHER side in scope; how many went.

    What is left once the rows inside the scope are gone joins an in-scope speaker to another
    scope's: voice-derived data of the purged scope. The other side's speaker row is never
    modified.
    """
    return _rowcount(
        db,
        delete(SpeakerMatch)
        .where(SpeakerMatch.id.in_(matches_touching(scope_speaker_ids(scope))))
        .execution_options(synchronize_session=False),
    )


def reset_profile_embedding_counters(db: Session, scope: PurgeScope) -> int:
    """Zero the embedding counters of the in-scope profiles that have any; how many changed."""
    return _rowcount(
        db,
        update(SpeakerProfile)
        .where(
            *scope.sql_filters(SpeakerProfile),
            or_(
                SpeakerProfile.embedding_count > 0,
                SpeakerProfile.last_embedding_update.isnot(None),
            ),
        )
        .values(embedding_count=0, last_embedding_update=None)
        .execution_options(synchronize_session=False),
    )
