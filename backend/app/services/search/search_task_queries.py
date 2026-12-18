"""The reads the search-index tasks (rebuild, reindex, integrity sweep, maintenance) make.

Each function takes the task's ``Session`` first and none commits. The whole-table reads are
paged by keyset (``app/db/keyset.py``) so no single statement loads a table: the caller still
gets one collection, as before.
"""

from __future__ import annotations

from collections.abc import Collection
from collections.abc import Iterable
from typing import Any

from sqlalchemy import ARRAY
from sqlalchemy import Select
from sqlalchemy import any_
from sqlalchemy import exists
from sqlalchemy import func
from sqlalchemy import literal
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm import defer

from app.core.enums import FileStatus
from app.db.keyset import Keyset
from app.db.keyset import after
from app.models.collection import CollectionMember
from app.models.file_facts import FileFacts
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.tag import FileTag
from app.models.tag import Tag
from app.models.transcript_segment import TranscriptSegment

#: Rows per statement of a whole-table key read.
KEY_PAGE_SIZE = 5000

_FILE_KEYSET = Keyset([MediaFile.id], ["asc"])
_SPEAKER_KEYSET = Keyset([Speaker.id], ["asc"])


def _key_pages(db: Session, stmt: Select[Any], keyset: Keyset) -> list[Any]:
    """Every row of ``stmt`` (ordered by ``keyset``), read ``KEY_PAGE_SIZE`` rows at a time."""
    rows: list[Any] = []
    cursor: tuple[Any, ...] | None = None
    while True:
        page = db.execute(
            after(stmt.order_by(*keyset.order_by()).limit(KEY_PAGE_SIZE), keyset, cursor)
        ).all()
        rows.extend(page)
        if len(page) < KEY_PAGE_SIZE:
            return rows
        cursor = keyset.values_of(page[-1])


def all_file_ids(db: Session) -> list[int]:
    """Primary keys of every media file."""
    return [int(row[0]) for row in _key_pages(db, select(MediaFile.id), _FILE_KEYSET)]


def all_file_uuids(db: Session) -> list[str]:
    """Public UUIDs of every media file."""
    stmt = select(MediaFile.id, MediaFile.uuid)
    return [str(row[1]) for row in _key_pages(db, stmt, _FILE_KEYSET)]


def all_speaker_uuids(db: Session) -> list[str]:
    """Public UUIDs of every speaker."""
    stmt = select(Speaker.id, Speaker.uuid)
    return [str(row[1]) for row in _key_pages(db, stmt, _SPEAKER_KEYSET)]


def _present(db: Session, column: Any, keys: Iterable[Any]) -> set[str]:
    """The keys that exist in ``column`` now, as strings: one ``= ANY(array)`` statement."""
    kind = column.type.python_type
    wanted = [key if isinstance(key, kind) else kind(key) for key in keys]
    if not wanted:
        return set()
    stmt = select(column).where(column == any_(literal(wanted, ARRAY(column.type))))
    return {str(row[0]) for row in db.execute(stmt)}


def present_file_ids(db: Session, keys: Iterable[Any]) -> set[str]:
    """Which of these file primary keys exist right now, as strings."""
    return _present(db, MediaFile.id, keys)


def present_file_uuids(db: Session, keys: Iterable[Any]) -> set[str]:
    """Which of these file UUIDs exist right now, as strings."""
    return _present(db, MediaFile.uuid, keys)


def present_speaker_uuids(db: Session, keys: Iterable[Any]) -> set[str]:
    """Which of these speaker UUIDs exist right now, as strings."""
    return _present(db, Speaker.uuid, keys)


def count_completed_files(db: Session) -> int:
    """How many files are ``completed``."""
    return db.query(MediaFile.id).filter(MediaFile.status == FileStatus.COMPLETED).count()


def count_files_not_in(db: Session, excluded: Collection[Any]) -> int:
    """How many files have a status outside ``excluded``."""
    return db.query(MediaFile.id).filter(MediaFile.status.notin_(excluded)).count()


def count_speakers(db: Session) -> int:
    """How many speaker rows exist."""
    return db.query(Speaker.id).count()


def completed_file_ids_after(db: Session, last_id: int, max_id: int, limit: int) -> list[int]:
    """Up to ``limit`` completed file ids in ``(last_id, max_id]``, ascending."""
    rows = (
        db.query(MediaFile.id)
        .filter(
            MediaFile.status == FileStatus.COMPLETED,
            MediaFile.id > last_id,
            MediaFile.id <= max_id,
        )
        .order_by(MediaFile.id)
        .limit(limit)
        .all()
    )
    return [int(row[0]) for row in rows]


def completed_corpus_bounds(db: Session) -> tuple[int, int]:
    """``(highest completed file id, how many completed files)``; zeros for an empty corpus."""
    max_id, count = (
        db.query(func.max(MediaFile.id), func.count(MediaFile.id))
        .filter(MediaFile.status == FileStatus.COMPLETED)
        .one()
    )
    return int(max_id or 0), int(count or 0)


def owner_ids_by_file_uuid(db: Session, file_ids: Collection[int]) -> dict[str, int]:
    """``uuid -> owner id`` of the files with these primary keys."""
    rows = db.query(MediaFile.uuid, MediaFile.user_id).filter(MediaFile.id.in_(file_ids)).all()
    return {str(uuid_): int(user_id) for uuid_, user_id in rows}


def completed_files_by_uuid(db: Session, file_uuids: Collection[str]) -> list[tuple[int, str]]:
    """``(id, uuid)`` of the completed files among ``file_uuids``."""
    rows = (
        db.query(MediaFile.id, MediaFile.uuid)
        .filter(MediaFile.uuid.in_(file_uuids), MediaFile.status == FileStatus.COMPLETED)
        .all()
    )
    return [(int(file_id), str(uuid_)) for file_id, uuid_ in rows]


def user_completed_file_ids(
    db: Session, user_id: int, file_uuids: Collection[str] | None = None
) -> list[int]:
    """Ids of the user's completed files, restricted to ``file_uuids`` when given, ascending."""
    query = db.query(MediaFile.id).filter(
        MediaFile.user_id == user_id,
        MediaFile.status == FileStatus.COMPLETED,
    )
    if file_uuids:
        query = query.filter(MediaFile.uuid.in_(file_uuids))
    return [int(row[0]) for row in query.order_by(MediaFile.id).all()]


def _lacks_facts() -> Any:
    has_segments = exists(
        select(TranscriptSegment.id).where(TranscriptSegment.media_file_id == MediaFile.id)
    )
    has_facts = exists(select(FileFacts.id).where(FileFacts.media_file_id == MediaFile.id))
    return (MediaFile.status == FileStatus.COMPLETED, has_segments, ~has_facts)


def count_files_missing_facts(db: Session) -> int:
    """How many completed files with segments have no ``file_facts`` row."""
    return db.query(MediaFile.id).filter(*_lacks_facts()).count()


def files_missing_facts(db: Session, limit: int) -> list[int]:
    """The newest ``limit`` completed files with segments and no ``file_facts`` row."""
    rows = (
        db.query(MediaFile.id)
        .filter(*_lacks_facts())
        .order_by(MediaFile.id.desc())
        .limit(limit)
        .all()
    )
    return [int(row[0]) for row in rows]


def completed_files_with_segments(db: Session) -> list[Any]:
    """``(uuid, user_id)`` of every completed file that has transcript segments."""
    has_segments = exists(
        select(TranscriptSegment.id).where(TranscriptSegment.media_file_id == MediaFile.id)
    )
    return (
        db.query(MediaFile.uuid, MediaFile.user_id)
        .filter(MediaFile.status == FileStatus.COMPLETED, has_segments)
        .all()
    )


def collection_ids_of_file(db: Session, file_id: int) -> list[int]:
    """Ids of the collections that hold the file."""
    rows = db.query(CollectionMember.collection_id).filter(
        CollectionMember.media_file_id == file_id
    )
    return [int(cid) for (cid,) in rows]


def tag_name_rows(db: Session, file_ids: Collection[int]) -> list[Any]:
    """``(media_file_id, tag name)`` of every tag on these files."""
    return (
        db.query(FileTag.media_file_id, Tag.name)
        .join(Tag, Tag.id == FileTag.tag_id)
        .filter(FileTag.media_file_id.in_(file_ids))
        .all()
    )


def file_segments_in_reading_order(db: Session, file_id: int) -> list[TranscriptSegment]:
    """Every segment of the file, ordered ``(start, end, id)``.

    A total order, so re-indexing the same transcript always groups the same turns.
    """
    return (
        db.query(TranscriptSegment)
        .filter(TranscriptSegment.media_file_id == file_id)
        .order_by(
            TranscriptSegment.start_time,
            TranscriptSegment.end_time,
            TranscriptSegment.id,
        )
        .all()
    )


def index_speaker_rows(db: Session, speaker_ids: Iterable[int]) -> list[Any]:
    """The columns the index needs to name each of these speakers (one statement)."""
    return (
        db.query(
            Speaker.id,
            Speaker.name,
            Speaker.display_name,
            Speaker.profile_id,
            Speaker.suggested_name,
            Speaker.confidence,
            Speaker.suggestion_source,
            Speaker.verified,
            Speaker.identity_source,
            Speaker.media_file_id,
        )
        .filter(Speaker.id.in_(list(speaker_ids)))
        .all()
    )


def files_for_index_page(db: Session, file_ids: Collection[int]) -> list[MediaFile]:
    """The files of one index page by id, without their three large columns."""
    return (
        db.query(MediaFile)
        .options(
            defer(MediaFile.summary_data),
            defer(MediaFile.metadata_raw),
            defer(MediaFile.waveform_data),
        )
        .filter(MediaFile.id.in_(file_ids))
        .order_by(MediaFile.id)
        .all()
    )


def speaker_label_row(db: Session, speaker_id: int) -> Any | None:
    """The columns that decide the speaker's canonical label, or ``None`` when it is gone."""
    return (
        db.query(
            Speaker.name,
            Speaker.display_name,
            Speaker.suggested_name,
            Speaker.confidence,
            Speaker.suggestion_source,
            Speaker.verified,
            Speaker.identity_source,
            Speaker.media_file_id,
        )
        .filter(Speaker.id == speaker_id)
        .first()
    )


def file_id_and_owner(db: Session, file_uuid: str) -> tuple[int, int] | None:
    """``(file id, owner id)`` of the file with this public UUID, or ``None``."""
    row = db.query(MediaFile.id, MediaFile.user_id).filter(MediaFile.uuid == file_uuid).first()
    return None if row is None else (int(row[0]), int(row[1]))


def file_title_row(db: Session, file_uuid: str) -> Any | None:
    """``(title, filename)`` of the file with this public UUID, or ``None``."""
    return db.query(MediaFile.title, MediaFile.filename).filter(MediaFile.uuid == file_uuid).first()
