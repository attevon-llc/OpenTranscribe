"""Rows behind the unassign rule: blacklists, cannot-link pairs and who is linked to what.

Functions take a ``Session`` and plain arguments; the deletes never commit.
"""

from collections.abc import Collection

from sqlalchemy import and_
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models.speaker import Speaker
from app.models.speaker import SpeakerCannotLink
from app.models.speaker import SpeakerClusterMember
from app.models.speaker import SpeakerProfile
from app.models.speaker import SpeakerProfileBlacklist


def blacklist_pairs(db: Session, speaker_ids: Collection[int]) -> list[tuple[int, int]]:
    """``(speaker id, profile id)`` of these speakers' profile blacklist rows."""
    rows = (
        db.query(SpeakerProfileBlacklist.speaker_id, SpeakerProfileBlacklist.profile_id)
        .filter(SpeakerProfileBlacklist.speaker_id.in_(list(speaker_ids)))
        .all()
    )
    return [(int(s), int(p)) for s, p in rows]


def cannot_link_pairs(db: Session, speaker_ids: Collection[int]) -> list[tuple[int, int]]:
    """``(speaker, partner)`` of every cannot-link row that names one of these speakers."""
    ids = list(speaker_ids)
    rows = (
        db.query(SpeakerCannotLink.speaker_id, SpeakerCannotLink.cannot_link_speaker_id)
        .filter(
            or_(
                SpeakerCannotLink.speaker_id.in_(ids),
                SpeakerCannotLink.cannot_link_speaker_id.in_(ids),
            )
        )
        .all()
    )
    return [(int(a), int(b)) for a, b in rows]


def cannot_link_pairs_within(db: Session, speaker_ids: Collection[int]) -> set[tuple[int, int]]:
    """The cannot-link rows whose both ends are among these speakers."""
    ids = list(speaker_ids)
    rows = (
        db.query(SpeakerCannotLink.speaker_id, SpeakerCannotLink.cannot_link_speaker_id)
        .filter(
            SpeakerCannotLink.speaker_id.in_(ids),
            SpeakerCannotLink.cannot_link_speaker_id.in_(ids),
        )
        .all()
    )
    return {(int(a), int(b)) for a, b in rows}


def linked_profile_ids(db: Session, speaker_ids: Collection[int]) -> dict[int, int]:
    """The profile each of these speakers is linked to (unlinked speakers are left out)."""
    rows = (
        db.query(Speaker.id, Speaker.profile_id)
        .filter(Speaker.id.in_(sorted(speaker_ids)), Speaker.profile_id.isnot(None))
        .all()
    )
    return {int(sid): int(pid) for sid, pid in rows if pid is not None}


def profile_names(db: Session, profile_ids: Collection[int]) -> dict[int, str]:
    """The name of each of these profiles."""
    rows = (
        db.query(SpeakerProfile.id, SpeakerProfile.name)
        .filter(SpeakerProfile.id.in_(sorted(profile_ids)))
        .all()
    )
    return {int(pid): str(name) for pid, name in rows}


def any_linked_to_profile(db: Session, speaker_ids: Collection[int], profile_id: int) -> bool:
    """Whether one of these speakers is linked to the profile."""
    return (
        db.query(Speaker.id)
        .filter(Speaker.id.in_(sorted(speaker_ids)), Speaker.profile_id == profile_id)
        .first()
        is not None
    )


def any_in_cluster(db: Session, speaker_ids: Collection[int], cluster_id: int) -> bool:
    """Whether one of these speakers is a member of the cluster (either representation)."""
    member_of = (
        db.query(SpeakerClusterMember.speaker_id)
        .filter(SpeakerClusterMember.cluster_id == cluster_id)
        .scalar_subquery()
    )
    return (
        db.query(Speaker.id)
        .filter(
            Speaker.id.in_(sorted(speaker_ids)),
            or_(Speaker.id.in_(member_of), Speaker.cluster_id == cluster_id),
        )
        .first()
        is not None
    )


def speaker_profile_id(db: Session, speaker_id: int) -> int | None:
    """The profile a speaker is linked to, or None."""
    value = db.query(Speaker.profile_id).filter(Speaker.id == speaker_id).scalar()
    return None if value is None else int(value)


def other_members_of_profile(db: Session, profile_id: int, except_speaker_id: int) -> list[int]:
    """Ids of the speakers linked to the profile, but for one."""
    rows = (
        db.query(Speaker.id)
        .filter(Speaker.profile_id == profile_id, Speaker.id != except_speaker_id)
        .all()
    )
    return [int(r[0]) for r in rows]


def delete_blacklist_row(db: Session, speaker_id: int, profile_id: int) -> None:
    """Drop one speaker's blacklist row for one profile; no commit."""
    db.query(SpeakerProfileBlacklist).filter(
        SpeakerProfileBlacklist.speaker_id == speaker_id,
        SpeakerProfileBlacklist.profile_id == profile_id,
    ).delete(synchronize_session=False)


def delete_cannot_links_between(db: Session, speaker_id: int, others: Collection[int]) -> None:
    """Drop the cannot-link rows, either direction, between a speaker and ``others``; no commit."""
    members = list(others)
    db.query(SpeakerCannotLink).filter(
        or_(
            and_(
                SpeakerCannotLink.speaker_id == speaker_id,
                SpeakerCannotLink.cannot_link_speaker_id.in_(members),
            ),
            and_(
                SpeakerCannotLink.speaker_id.in_(members),
                SpeakerCannotLink.cannot_link_speaker_id == speaker_id,
            ),
        )
    ).delete(synchronize_session=False)
