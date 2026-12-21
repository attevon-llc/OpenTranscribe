"""The playback queries. SQL lives here, in the repository layer, never in a handler or a task.

* :func:`access_row` is the per-request re-check behind every playlist, init and segment
  request: one SELECT by ``media_file.uuid`` (unique index), filtered by the one availability
  rule, so a trashed, quarantined or deleted file stops playing before its token expires.
* :func:`store_profile` is the one writer of ``media_file.playback_profile``.
* :func:`pre_render_row`, :func:`pre_render_page`, :func:`set_pre_render_path` and
  :func:`retire_stored_render` serve the ``pre_render`` storage mode (the page walks the primary
  key, as the migration pages do). A stored render's record lives in the profile document
  (``pre_render_storage.RENDER_KEY``), written and removed in the same UPDATE as its path.
* :func:`legacy_rendition_page` and :func:`profileless_page` page the one-time migration by
  ``media_file.id`` cursor (primary key; the first also by the partial index
  ``uq_media_file_playback_path``), never ``OFFSET``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from typing import cast
from uuid import UUID

from sqlalchemy import CursorResult
from sqlalchemy import func
from sqlalchemy import literal
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.services.files.file_availability import available_pred
from app.services.playback.pre_render_storage import RENDER_KEY

#: Suffix of the stored AAC/M4A renditions v0.8.0 retires (plan section 7).
LEGACY_RENDITION_SUFFIX = ".playback.m4a"


@dataclass(frozen=True)
class MigrationRow:
    """One file the playback migration visits."""

    id: int
    uuid: str
    storage_path: str | None
    playback_path: str | None
    audio_stream_index: int | None


@dataclass(frozen=True)
class AccessRow:
    """What a playback request re-checks, and what a re-registration needs."""

    user_id: int
    organization_id: int | None
    storage_path: str | None


@dataclass(frozen=True)
class PreRenderRow:
    """What rendering one file ahead of time needs."""

    id: int
    uuid: str
    storage_path: str
    playback_path: str | None
    playback_profile: dict[str, Any] | None
    audio_stream_index: int | None


_PRE_RENDER_COLUMNS = (
    MediaFile.id,
    MediaFile.uuid,
    MediaFile.storage_path,
    MediaFile.playback_path,
    MediaFile.playback_profile,
    MediaFile.audio_stream_index,
)


def _pre_render_rows(rows: list[Any]) -> list[PreRenderRow]:
    return [
        PreRenderRow(
            id=int(r.id),
            uuid=str(r.uuid),
            storage_path=str(r.storage_path),
            playback_path=str(r.playback_path) if r.playback_path else None,
            playback_profile=dict(r.playback_profile) if r.playback_profile else None,
            audio_stream_index=None if r.audio_stream_index is None else int(r.audio_stream_index),
        )
        for r in rows
    ]


def pre_render_row(db: Session, file_uuid: UUID | str) -> PreRenderRow | None:
    """An available file with an original, by uuid (the unique index); ``None`` otherwise."""
    rows = (
        db.query(*_PRE_RENDER_COLUMNS)
        .filter(
            MediaFile.uuid == file_uuid,
            MediaFile.storage_path.is_not(None),
            MediaFile.storage_path != "",
            available_pred(),
        )
        .all()
    )
    return _pre_render_rows(rows)[0] if rows else None


def file_uuid_of(db: Session, file_id: int) -> str | None:
    """A file's public uuid by primary key."""
    value = db.query(MediaFile.uuid).filter(MediaFile.id == file_id).scalar()
    return None if value is None else str(value)


def pre_render_page(db: Session, after_id: int, limit: int) -> list[PreRenderRow]:
    """Available files with an original and a profile, stored render or not, by id cursor.

    Whether a file still needs a render (none, or one made for other settings) is decided from
    the row (``pre_render_storage.fresh_segments``), not in SQL.
    """
    rows = (
        db.query(*_PRE_RENDER_COLUMNS)
        .filter(
            MediaFile.playback_profile.is_not(None),
            MediaFile.storage_path.is_not(None),
            MediaFile.storage_path != "",
            available_pred(),
            MediaFile.id > after_id,
        )
        .order_by(MediaFile.id)
        .limit(limit)
        .all()
    )
    return _pre_render_rows(rows)


def _profile_or_empty() -> Any:
    return func.coalesce(MediaFile.playback_profile, literal({}, type_=JSONB))


def set_pre_render_path(db: Session, file_id: int, path: str, record: dict[str, Any]) -> bool:
    """Point a file at its stored render and record what it was made for.

    Only while it has none and is still available: a takedown or a trashing that commits first
    must not gain a new object. Does not commit.
    """
    result = db.execute(
        update(MediaFile)
        .where(MediaFile.id == file_id, MediaFile.playback_path.is_(None), available_pred())
        .values(
            playback_path=path,
            playback_profile=_profile_or_empty().op("||")(
                literal({RENDER_KEY: record}, type_=JSONB)
            ),
        )
    )
    return bool(cast(CursorResult[Any], result).rowcount)


def retire_stored_render(db: Session, file_id: int, path: str) -> bool:
    """Unlink a stale stored render (its path and its record), only while ``path`` is still it.

    Does not commit; the caller deletes the objects after the commit.
    """
    result = db.execute(
        update(MediaFile)
        .where(MediaFile.id == file_id, MediaFile.playback_path == path)
        .values(playback_path=None, playback_profile=_profile_or_empty().op("-")(RENDER_KEY))
    )
    return bool(cast(CursorResult[Any], result).rowcount)


def access_row(db: Session, file_uuid: UUID | str) -> AccessRow | None:
    """The owner, tenant and original of an available file, or ``None`` when it is not."""
    row = (
        db.query(MediaFile.user_id, MediaFile.organization_id, MediaFile.storage_path)
        .filter(MediaFile.uuid == file_uuid, available_pred())
        .first()
    )
    if row is None:
        return None
    return AccessRow(
        user_id=int(row.user_id),
        organization_id=None if row.organization_id is None else int(row.organization_id),
        storage_path=str(row.storage_path) if row.storage_path else None,
    )


def store_profile(db: Session, file_id: int, profile: dict[str, Any] | None) -> None:
    """Write (or clear) a file's playback profile, the one writer of the column. Does not commit."""
    db.execute(update(MediaFile).where(MediaFile.id == file_id).values(playback_profile=profile))


def store_profile_if_missing(db: Session, file_id: int, profile: dict[str, Any]) -> bool:
    """Write ``profile`` only while the file has none: the backfill never overwrites a fresher one."""
    result = db.execute(
        update(MediaFile)
        .where(MediaFile.id == file_id, MediaFile.playback_profile.is_(None))
        .values(playback_profile=profile)
    )
    return bool(cast(CursorResult[Any], result).rowcount)


def clear_legacy_rendition(
    db: Session, file_id: int, old_path: str, profile: dict[str, Any] | None
) -> bool:
    """Clear a retired rendition's path (and store the file's profile when it has none).

    Matches on ``old_path`` too, so a row that was re-rendered after the page was read is left alone.
    """
    values: dict[str, Any] = {"playback_path": None}
    if profile is not None:
        values["playback_profile"] = func.coalesce(
            MediaFile.playback_profile, literal(profile, type_=JSONB)
        )
    result = db.execute(
        update(MediaFile)
        .where(MediaFile.id == file_id, MediaFile.playback_path == old_path)
        .values(**values)
    )
    return bool(cast(CursorResult[Any], result).rowcount)


def _migration_rows(rows: list[Any]) -> list[MigrationRow]:
    return [
        MigrationRow(
            id=int(r.id),
            uuid=str(r.uuid),
            storage_path=str(r.storage_path) if r.storage_path else None,
            playback_path=str(r.playback_path) if r.playback_path else None,
            audio_stream_index=None if r.audio_stream_index is None else int(r.audio_stream_index),
        )
        for r in rows
    ]


_MIGRATION_COLUMNS = (
    MediaFile.id,
    MediaFile.uuid,
    MediaFile.storage_path,
    MediaFile.playback_path,
    MediaFile.audio_stream_index,
)


def legacy_rendition_page(db: Session, after_id: int, limit: int) -> list[MigrationRow]:
    """Files whose ``playback_path`` is a stored ``.playback.m4a``, by id cursor."""
    rows = (
        db.query(*_MIGRATION_COLUMNS)
        .filter(
            MediaFile.playback_path.is_not(None),
            MediaFile.playback_path != "",
            MediaFile.playback_path.like(f"%{LEGACY_RENDITION_SUFFIX}"),
            MediaFile.id > after_id,
        )
        .order_by(MediaFile.id)
        .limit(limit)
        .all()
    )
    return _migration_rows(rows)


def profileless_page(db: Session, after_id: int, limit: int) -> list[MigrationRow]:
    """Files with an original and no playback profile yet, by id cursor."""
    rows = (
        db.query(*_MIGRATION_COLUMNS)
        .filter(
            MediaFile.playback_profile.is_(None),
            MediaFile.storage_path.is_not(None),
            MediaFile.id > after_id,
        )
        .order_by(MediaFile.id)
        .limit(limit)
        .all()
    )
    return _migration_rows(rows)
