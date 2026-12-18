"""SQL of one purge pass (:mod:`app.services.privacy.purge`) that no sibling module owns (#1280).

The repository layer of the inferred-gender purge and of the status refresh after a voiceprint
purge, plus the two helpers every purge repository shares: :func:`rowcount` and :func:`id_in`.
Every function takes the session first and never commits. An id list is bound as ONE array
(``id = ANY(:ids)``,
https://www.postgresql.org/docs/17/functions-comparisons.html#FUNCTIONS-COMPARISON-ANY-SOME-ARRAY),
so the number of statements does not depend on the size of the scope. Plans:
``tests/unit/privacy/test_purge_queries_plans.py``; statement counts:
``test_purge_queries_statement_count.py``.
"""

from __future__ import annotations

from collections.abc import Iterable
from collections.abc import Iterator
from typing import TYPE_CHECKING
from typing import Any
from typing import cast

from sqlalchemy import ARRAY
from sqlalchemy import Integer
from sqlalchemy import Text
from sqlalchemy import any_
from sqlalchemy import func
from sqlalchemy import literal
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.orm import selectinload
from sqlalchemy.sql import cast as sql_cast

from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile

if TYPE_CHECKING:
    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

    from app.services.privacy.purge_scope import PurgeScope

#: Rows a streamed read holds in memory at once.
_STREAM_BATCH = 500


def rowcount(db: Session, statement: Any) -> int:
    """Execute a DML statement and return how many rows it touched."""
    return int(cast("CursorResult[Any]", db.execute(statement)).rowcount or 0)


def id_in(column: Any, ids: Iterable[int]) -> Any:
    """``column = ANY(array of ids)``: one bind parameter whatever the length of ``ids``."""
    return column == any_(literal(sorted(set(ids)), ARRAY(Integer)))


def _inferred_gender() -> tuple[Any, ...]:
    """A speaker whose gender is an inference (the user has not confirmed it)."""
    return (
        or_(
            Speaker.gender_confirmed_by_user.is_(None), Speaker.gender_confirmed_by_user.is_(False)
        ),
        or_(
            Speaker.predicted_gender.isnot(None),
            Speaker.attribute_confidence.has_key("gender"),
            Speaker.attribute_confidence.has_key("alignment"),
            Speaker.attribute_confidence.has_key("alignment_hint"),
        ),
    )


def clear_inferred_gender(db: Session, scope: PurgeScope) -> int:
    """Clear ``predicted_gender``, its confidence keys and its timestamp in ``scope``."""

    def drop(key: str) -> Any:
        return sql_cast(literal(key), Text)

    bag = Speaker.attribute_confidence.op("-")(drop("gender"))
    bag = bag.op("-")(drop("alignment"))
    bag = bag.op("-")(drop("alignment_hint"))
    return rowcount(
        db,
        update(Speaker)
        .where(*scope.speaker_filters(), *_inferred_gender())
        .values(predicted_gender=None, attribute_confidence=bag, attributes_predicted_at=None)
        .execution_options(synchronize_session=False),
    )


def count_inferred_gender(db: Session, scope: PurgeScope) -> int:
    """Speakers in ``scope`` still carrying an inferred (unconfirmed) gender."""
    statement = (
        select(func.count())
        .select_from(Speaker)
        .where(*scope.speaker_filters(), *_inferred_gender())
    )
    return int(db.execute(statement).scalar_one() or 0)


def speakers_with_profile(db: Session, speaker_ids: Iterable[int]) -> Iterator[Speaker]:
    """The speakers with their profile loaded, streamed ``_STREAM_BATCH`` rows at a time.

    ``selectinload``: the status reads ``speaker.profile``, a lazy load per row otherwise
    (https://docs.sqlalchemy.org/en/20/orm/queryguide/relationships.html#selectin-eager-loading).
    """
    statement = (
        select(Speaker)
        .options(selectinload(Speaker.profile))
        .where(id_in(Speaker.id, speaker_ids))
        .order_by(Speaker.id)
        .execution_options(yield_per=_STREAM_BATCH)
    )
    yield from db.execute(statement).scalars()


def update_speaker_statuses(db: Session, updates: list[dict[str, Any]]) -> None:
    """Write each speaker's recomputed status columns: one executemany by primary key."""
    if updates:
        db.execute(update(Speaker), updates)


def file_triples(db: Session, file_ids: Iterable[int]) -> list[tuple[int, str, int]]:
    """``(id, uuid, owner id)`` of the files, in id order."""
    statement = (
        select(MediaFile.id, MediaFile.uuid, MediaFile.user_id)
        .where(id_in(MediaFile.id, file_ids))
        .order_by(MediaFile.id)
    )
    return [(int(row[0]), str(row[1]), int(row[2])) for row in db.execute(statement)]


def profile_uuids(db: Session, profile_ids: Iterable[int]) -> set[str]:
    """The uuids of the profiles."""
    statement = select(SpeakerProfile.uuid).where(id_in(SpeakerProfile.id, profile_ids))
    return {str(row[0]) for row in db.execute(statement)}


def zero_profile_embedding_counts(db: Session, profile_ids: Iterable[int]) -> int:
    """Set ``embedding_count`` to 0 on the profiles; returns how many rows changed."""
    return rowcount(
        db,
        update(SpeakerProfile)
        .where(id_in(SpeakerProfile.id, profile_ids))
        .values(embedding_count=0)
        .execution_options(synchronize_session=False),
    )
