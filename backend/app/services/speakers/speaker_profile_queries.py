"""Speaker-profile list, count and membership queries behind the profile endpoints.

The endpoints decide who may see which profiles (``org_scope_pred``, the accessible-id lists)
and pass the result in as a SQL criterion. Functions take a ``Session`` and plain arguments and
never commit.
"""

from collections.abc import Collection

from sqlalchemy import ColumnExpressionArgument
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.keyset import PAGE_LIMIT_DEFAULT
from app.db.keyset import Keyset
from app.db.keyset import after
from app.db.keyset import split_page
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerCluster
from app.models.speaker import SpeakerCollection
from app.models.speaker import SpeakerCollectionMember
from app.models.speaker import SpeakerProfile
from app.models.user import User
from app.services.access.request_context import RequestContext
from app.services.access.tenant_scope import context_scope_criterion
from app.services.files.file_availability import available_pred
from app.services.privacy.redact_view import PrivacyView
from app.services.privacy.redact_view import machine_identity_clauses


def users_with_ids(db: Session, user_ids: Collection[int]) -> list[User]:
    """The users with these ids."""
    return db.query(User).filter(User.id.in_(user_ids)).all()


#: Newest first by id (the primary key); a tenant's page is a backward range of
#: ``ix_speaker_profile_org_id_id``.
PROFILE_KEYSET = Keyset([SpeakerProfile.id], ["desc"])


def list_profiles(
    db: Session,
    criterion: ColumnExpressionArgument[bool] | None,
    *,
    collection_id: int | None = None,
    limit: int = PAGE_LIMIT_DEFAULT,
    cursor: str | None = None,
) -> tuple[list[SpeakerProfile], str | None]:
    """A keyset page of the profiles satisfying ``criterion`` (``None`` = all), newest first.

    Optionally only a collection's members. Returns the page and the cursor after it
    (``None``: the last page).

    Raises:
        InvalidCursorError: ``cursor`` is not a profile-list cursor (the API answers 422).
    """
    stmt = select(SpeakerProfile)
    if criterion is not None:
        stmt = stmt.where(criterion)
    if collection_id is not None:
        stmt = stmt.join(SpeakerCollectionMember).where(
            SpeakerCollectionMember.collection_id == collection_id
        )
    stmt = after(stmt, PROFILE_KEYSET, PROFILE_KEYSET.parse(cursor))
    rows = db.execute(stmt.order_by(*PROFILE_KEYSET.order_by()).limit(limit + 1)).scalars().all()
    return split_page(rows, limit, PROFILE_KEYSET)


def profile_ids_owned_by(db: Session, user_id: int) -> set[int]:
    """Ids of the profiles the user owns."""
    rows = db.query(SpeakerProfile.id).filter(SpeakerProfile.user_id == user_id).all()
    return {row[0] for row in rows}


def profile_media_instance_counts(
    db: Session, profile_ids: list[int], *, include_quarantined: bool = False
) -> dict[int, tuple[int, int]]:
    """Per-profile ``(media_count, instance_count)`` over available files only.

    Hides voiceprint links the policy hides, and every speaker of an unavailable (trashed or
    quarantined) file: the profile would otherwise report appearances no read surface shows.
    ``include_quarantined`` is the list exemption (``unavailable_list_exempt``).
    """
    # A link a voiceprint made is not counted while its file's voiceprints are off
    # (#1280): the profile would otherwise report appearances the speaker pages hide.
    # Decided per speaker by its FILE's scope; a person's own link is always counted.
    _name_hidden, link_hidden = machine_identity_clauses(
        PrivacyView(db),
        select(Speaker.media_file_id).where(Speaker.profile_id.in_(profile_ids)),
    )
    count_rows = (
        db.query(
            Speaker.profile_id,
            func.count(func.distinct(Speaker.media_file_id)).label("media_count"),
            func.count(Speaker.id).label("instance_count"),
        )
        .join(MediaFile, MediaFile.id == Speaker.media_file_id)
        .filter(
            Speaker.profile_id.in_(profile_ids),
            ~link_hidden,
            available_pred(include_quarantined=include_quarantined),
        )
        .group_by(Speaker.profile_id)
        .all()
    )
    return {row.profile_id: (row.media_count, row.instance_count) for row in count_rows}


def speakers_linked_to(db: Session, profile_id: int) -> list[Speaker]:
    """Every speaker linked to the profile."""
    return db.query(Speaker).filter(Speaker.profile_id == profile_id).all()


def media_file_ids_linked_to(db: Session, profile_id: int) -> set[int]:
    """Distinct ids of the files holding a speaker linked to the profile, without loading the speakers.

    Index: the ``speaker.profile_id`` index; a heavily used profile links thousands of speakers.
    """
    rows = db.execute(
        select(Speaker.media_file_id).where(Speaker.profile_id == profile_id).distinct()
    ).scalars()
    return {int(media_file_id) for media_file_id in rows}


def clusters_promoted_to(db: Session, profile_id: int) -> list[SpeakerCluster]:
    """Every cluster promoted to the profile."""
    return (
        db.query(SpeakerCluster).filter(SpeakerCluster.promoted_to_profile_id == profile_id).all()
    )


def user_collections(db: Session, user_id: int, ctx: RequestContext) -> list[SpeakerCollection]:
    """The user's own speaker collections within the request's tenant."""
    return (
        db.query(SpeakerCollection)
        .filter(context_scope_criterion(SpeakerCollection, ctx))
        .filter(SpeakerCollection.user_id == user_id)
        .all()
    )
