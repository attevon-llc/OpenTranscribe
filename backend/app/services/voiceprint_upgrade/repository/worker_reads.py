"""Reads the migration worker needs beyond the item rows: the file, its speakers, their segments.

Each function is one statement over a bounded set of ids (one file, or one page of speakers or
profiles), returns plain data and never commits. Narrow columns only: the step holds no ORM row
across the engine or OpenSearch work that follows.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services.voiceprint_upgrade.repository._common import page as _page


@dataclass(frozen=True)
class FileSnapshot:
    """What a step needs of the media file: where the bytes are and whose they are."""

    id: int
    uuid: str
    storage_path: str
    audio_stream_index: int | None
    user_id: int
    organization_id: int | None


def file_snapshot(db: Session, media_file_id: int) -> FileSnapshot | None:
    """The file row's location and scope, or ``None`` when the file is gone (primary key)."""
    row = db.execute(
        text(
            "SELECT id, uuid, storage_path, audio_stream_index, user_id, organization_id "
            "FROM media_file WHERE id = :id"
        ),
        {"id": media_file_id},
    ).first()
    if row is None:
        return None
    return FileSnapshot(
        int(row[0]),
        str(row[1]),
        str(row[2] or ""),
        int(row[3]) if row[3] is not None else None,
        int(row[4]),
        int(row[5]) if row[5] is not None else None,
    )


@dataclass(frozen=True)
class SpeakerRow:
    """The columns a voiceprint document and the identity rules need. Read only, never written."""

    id: int
    uuid: str
    name: str
    display_name: str | None
    profile_id: int | None
    profile_uuid: str | None
    identity_source: str | None

    @property
    def has_identity(self) -> bool:
        """A person or a matcher gave it a name or a profile: someone must see what happens."""
        return self.profile_id is not None or bool(self.display_name)


def speaker_rows(db: Session, speaker_ids: Sequence[int]) -> dict[int, SpeakerRow]:
    """The speakers that still exist, by id (``speaker`` primary key, one statement)."""
    ids = sorted({int(i) for i in speaker_ids})
    if not ids:
        return {}
    rows = db.execute(
        text(
            "SELECT sp.id, sp.uuid, sp.name, sp.display_name, sp.profile_id, p.uuid, "
            "sp.identity_source FROM speaker sp "
            "LEFT JOIN speaker_profile p ON p.id = sp.profile_id "
            "WHERE sp.id = ANY(CAST(:ids AS integer[]))"
        ),
        {"ids": ids},
    ).all()
    return {
        int(r[0]): SpeakerRow(
            int(r[0]),
            str(r[1]),
            str(r[2]),
            r[3],
            int(r[4]) if r[4] is not None else None,
            str(r[5]) if r[5] is not None else None,
            r[6],
        )
        for r in rows
    }


def speaker_segments(
    db: Session, media_file_id: int, speaker_ids: Sequence[int]
) -> list[tuple[int, float, float]]:
    """``(speaker_id, start, end)`` of the file's segments of these speakers, in time order.

    One statement through ``uq_transcript_segment_content`` (leading ``media_file_id``); only
    the three columns the window rule reads.
    """
    ids = sorted({int(i) for i in speaker_ids})
    if not ids:
        return []
    rows = db.execute(
        text(
            "SELECT speaker_id, start_time, end_time FROM transcript_segment "
            "WHERE media_file_id = :file AND speaker_id = ANY(CAST(:ids AS integer[])) "
            "ORDER BY start_time"
        ),
        {"file": media_file_id, "ids": ids},
    ).all()
    return [(int(s), float(a), float(b)) for s, a, b in rows]


def linked_profiles(db: Session, speaker_ids: Sequence[int]) -> dict[int, int]:
    """``{speaker_id: profile_id}`` for those of these speakers linked to a profile."""
    ids = sorted({int(i) for i in speaker_ids})
    if not ids:
        return {}
    rows = db.execute(
        text(
            "SELECT id, profile_id FROM speaker "
            "WHERE id = ANY(CAST(:ids AS integer[])) AND profile_id IS NOT NULL"
        ),
        {"ids": ids},
    ).all()
    return {int(s): int(p) for s, p in rows}


@dataclass(frozen=True)
class ProfileState:
    """A profile and the voice state the rebuild left it in."""

    id: int
    uuid: str
    user_id: int
    voice_state: str


def profiles_page(db: Session, after_profile_id: int, limit: int) -> list[ProfileState]:
    """Every profile, keyset on its primary key (the last rebuild and verify walk all of them)."""
    rows = db.execute(
        text(
            "SELECT id, uuid, user_id, voice_state FROM speaker_profile "
            "WHERE id > :after ORDER BY id LIMIT :limit"
        ),
        {"after": after_profile_id, "limit": _page(limit)},
    ).all()
    return [ProfileState(int(i), str(u), int(o), str(v)) for i, u, o, v in rows]


@dataclass(frozen=True)
class CatchupFile:
    """A file uploaded during the run that still has a speaker nobody has identified."""

    id: int
    user_id: int


def catchup_files(
    db: Session, since: datetime, after_file_id: int, limit: int
) -> list[CatchupFile]:
    """Files uploaded at or after ``since`` with an unnamed, unlinked speaker; keyset on id.

    Walks ``media_file``'s primary key from ``after_file_id``; the ``EXISTS`` probe goes through
    ``speaker``'s ``media_file_id`` index.
    """
    rows = db.execute(
        text(
            "SELECT mf.id, mf.user_id FROM media_file mf "
            "WHERE mf.id > :after AND mf.upload_time >= :since AND EXISTS ("
            "  SELECT 1 FROM speaker sp WHERE sp.media_file_id = mf.id "
            "  AND sp.profile_id IS NULL AND sp.display_name IS NULL) "
            "ORDER BY mf.id LIMIT :limit"
        ),
        {"after": after_file_id, "since": since, "limit": _page(limit)},
    ).all()
    return [CatchupFile(int(i), int(u)) for i, u in rows]


def unidentified_speakers(db: Session, media_file_ids: Sequence[int]) -> dict[int, dict[int, str]]:
    """``{file_id: {speaker_id: uuid}}`` of these files' unnamed, unlinked speakers."""
    ids = sorted({int(i) for i in media_file_ids})
    if not ids:
        return {}
    rows = db.execute(
        text(
            "SELECT media_file_id, id, uuid FROM speaker "
            "WHERE media_file_id = ANY(CAST(:ids AS integer[])) "
            "AND profile_id IS NULL AND display_name IS NULL"
        ),
        {"ids": ids},
    ).all()
    out: dict[int, dict[int, str]] = {}
    for file_id, speaker_id, speaker_uuid in rows:
        out.setdefault(int(file_id), {})[int(speaker_id)] = str(speaker_uuid)
    return out


def done_speakers(
    db: Session, run_id: int, after_speaker_id: int, limit: int
) -> list[tuple[int, str]]:
    """``(speaker_id, uuid)`` of the run's ``done`` items, keyset on speaker id (verify's count).

    Through ``uq_voiceprint_upgrade_item_run_speaker``.
    """
    rows = db.execute(
        text(
            "SELECT i.speaker_id, sp.uuid FROM voiceprint_upgrade_item i "
            "JOIN speaker sp ON sp.id = i.speaker_id "
            "WHERE i.run_id = :run AND i.status = 'done' AND i.speaker_id > :after "
            "ORDER BY i.speaker_id LIMIT :limit"
        ),
        {"run": run_id, "after": after_speaker_id, "limit": _page(limit)},
    ).all()
    return [(int(s), str(u)) for s, u in rows]


def profile_uuids(db: Session, profile_ids: Sequence[int]) -> dict[int, str]:
    """``{profile_id: uuid}`` for a page of profiles (primary key, one statement)."""
    ids = sorted({int(i) for i in profile_ids})
    if not ids:
        return {}
    rows = db.execute(
        text("SELECT id, uuid FROM speaker_profile WHERE id = ANY(CAST(:ids AS integer[]))"),
        {"ids": ids},
    ).all()
    return {int(i): str(u) for i, u in rows}


def speaker_by_uuid(db: Session, speaker_uuid: str) -> tuple[int, int, int] | None:
    """``(speaker_id, media_file_id, owner_id)`` of a speaker by its public uuid (unique index)."""
    row = db.execute(
        text("SELECT id, media_file_id, user_id FROM speaker WHERE uuid = CAST(:u AS uuid)"),
        {"u": str(speaker_uuid)},
    ).first()
    return (int(row[0]), int(row[1]), int(row[2])) if row else None
