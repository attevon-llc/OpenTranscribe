"""The statements the archive assembly needs over ``live_session`` and its file (repository layer).

Nothing here commits: the caller owns the transaction. Each single read is one row by a unique key
(``live_session.uuid``, ``media_file.id``), so there is no plan to read; :func:`pending_assemblies`
is a lookup by ``media_file.uuid`` (unique index) and ``live_session.media_file_id`` (unique
index), pinned by ``test_live_session_query_plans.py``.
"""

from __future__ import annotations

import uuid as uuid_pkg
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING
from typing import Any

from sqlalchemy import any_
from sqlalchemy import bindparam
from sqlalchemy import func
from sqlalchemy import literal
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID

from app.models.live_session import LiveSession
from app.models.media import MediaFile
from app.services.files.file_availability import available_pred
from app.services.holds.hold_guard import not_held_pred
from app.services.takedown.takedown_processing_hold import under_takedown_pred

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


@dataclass(frozen=True)
class AssemblyTarget:
    """What the assembly task needs to know about one session, as plain data."""

    session_id: int
    media_file_id: int
    user_id: int
    file_uuid: str
    state: str
    end_reason: str | None
    storage_path: str
    archive: dict[str, Any] | None
    #: The file is under takedown: nothing is assembled or started until its release (D-046).
    quarantined: bool = False
    #: The file is in the trash: nothing is assembled or started until its restore.
    trashed: bool = False


def assembly_target(db: Session, session_uuid: uuid_pkg.UUID) -> AssemblyTarget | None:
    """The session joined to its file, or ``None`` when either is gone."""
    row = db.execute(
        select(
            LiveSession.id,
            LiveSession.media_file_id,
            MediaFile.user_id,
            MediaFile.uuid,
            LiveSession.state,
            LiveSession.end_reason,
            MediaFile.storage_path,
            LiveSession.archive,
            under_takedown_pred(),
            available_pred(include_quarantined=True),
        )
        .join(MediaFile, MediaFile.id == LiveSession.media_file_id)
        .where(LiveSession.uuid == session_uuid)
    ).one_or_none()
    if row is None:
        return None
    session_id, file_id, user_id, file_uuid, state, reason, storage_path, archive, held, live = row
    return AssemblyTarget(
        int(session_id),
        int(file_id),
        int(user_id),
        str(file_uuid),
        str(state),
        reason,
        str(storage_path or ""),
        dict(archive) if archive else None,
        bool(held),
        not live,
    )


def attach_assembled(
    db: Session, media_file_id: int, object_key: str, size_bytes: int, content_type: str
) -> bool:
    """Point the file at the assembled recording, under a row lock.

    Returns:
        ``False`` when the file already has another recording (the browser's backup replaced the
        engine's archive while it was being assembled); nothing is written then.
    """
    media = db.execute(
        select(MediaFile).where(MediaFile.id == media_file_id).with_for_update()
    ).scalar_one()
    if media.storage_path and media.storage_path != object_key:
        return False
    media.storage_path = object_key
    media.file_size = size_bytes
    media.content_type = content_type
    db.flush()
    return True


def mark_file_failed(db: Session, media_file_id: int, message: str, category: str) -> None:
    """Take the file out of ``PROCESSING`` into ``ERROR`` with a fixed user-facing ``message``.

    The same columns the pipeline's failure sites write (``last_error_message``, the retry
    ``error_category``), through the takedown-aware status writer so a quarantined or held file
    keeps its verdict.
    """
    from datetime import UTC

    from app.core.enums import FileStatus
    from app.services.takedown.takedown_service import apply_processing_status
    from app.services.takedown.takedown_service import stamp_completion_time

    media = db.execute(
        select(MediaFile).where(MediaFile.id == media_file_id).with_for_update()
    ).scalar_one()
    media.last_error_message = message
    media.error_category = category
    apply_processing_status(media, FileStatus.ERROR)
    stamp_completion_time(media, datetime.now(UTC))
    db.flush()


def merge_archive(db: Session, live_session_id: int, fields: dict[str, Any]) -> None:
    """Add ``fields`` to the session's ``archive`` document (a new dict, so the change is seen)."""
    row = db.execute(
        select(LiveSession).where(LiveSession.id == live_session_id).with_for_update()
    ).scalar_one()
    row.archive = {**(row.archive or {}), **fields}
    db.flush()


def merge_archive_many(
    db: Session, live_session_ids: Sequence[int], fields: dict[str, Any]
) -> None:
    """Add ``fields`` to the ``archive`` document of every listed session, in one statement."""
    if not live_session_ids:
        return
    db.execute(
        update(LiveSession)
        .where(LiveSession.id.in_(live_session_ids))
        .values(
            archive=func.coalesce(LiveSession.archive, literal({}, JSONB)).op("||")(
                literal(fields, JSONB)
            )
        )
        .execution_options(synchronize_session=False)
    )


@dataclass(frozen=True)
class PendingAssembly:
    """An over session whose recording the assembly has not written yet, as plain data."""

    session_id: int
    session_uuid: uuid_pkg.UUID
    ended_at: datetime | None
    archive: dict[str, Any] | None


def pending_assemblies(db: Session, file_uuids: Sequence[uuid_pkg.UUID]) -> list[PendingAssembly]:
    """Of ``file_uuids``, the sessions ``ended``/``abandoned`` (never revoked) with no recording.

    The files a hold freezes are left out: the assembly is not a content change (it creates the
    recording), but a held file's parts are kept untouched until the hold is released, and the
    next tick picks the session up then. A quarantined file is left out too (D-046): the
    assembly would write a recording object carrying no quarantine tag and start a batch pass;
    ``takedown.release_restart`` queues it on release. So is a trashed one, until its restore
    (``files.file_availability``).
    """
    if not file_uuids:
        return []
    rows = db.execute(
        select(LiveSession.id, LiveSession.uuid, LiveSession.ended_at, LiveSession.archive)
        .join(MediaFile, MediaFile.id == LiveSession.media_file_id)
        .where(
            MediaFile.uuid
            == any_(bindparam("keys", list(file_uuids), type_=ARRAY(UUID(as_uuid=True)))),
            LiveSession.state.in_(("ended", "abandoned")),
            func.coalesce(LiveSession.end_reason, "") != "revoked",
            func.coalesce(MediaFile.storage_path, "") == "",
            not_held_pred(),
            available_pred(),
        )
    )
    return [
        PendingAssembly(int(i), u, ended_at, dict(archive) if archive else None)
        for i, u, ended_at, archive in rows
    ]
