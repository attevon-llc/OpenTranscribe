"""What a finished live session says about its recording (issue #69, plan 9, owner decision O-4).

The session row's ``archive`` document says whether the engine's recording is whole: the
engine's own verdict (``complete``), the spans no segment holds (``holes``, and ``holes_filled``
once the assembly laid silence into them) and a refused assembly (``assembly_error``). The file
page offers the browser's backup when it is not, and ``POST /live/sessions/{uuid}/recover``
accepts it; both ask :func:`recoverable`, so the button is never shown for a request the server
would refuse.

Pure functions over the document, plus :func:`describe` for the one read the file detail needs.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING
from typing import Any

from app.core.enums import FileStatus
from app.models.live_session import CONTROL_STATES
from app.schemas.live import LiveRecordingState
from app.services.live import session_queries as q
from app.services.live.archive_keys import SAMPLE_RATE
from app.services.live.archive_keys import is_archive_key

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.models.media import MediaFile

#: States in which the engine's side is over.
FINISHED_STATES = ("ended", "abandoned")
#: File statuses in which no pipeline is reading the recording, so it may be replaced.
IDLE_STATUSES = (FileStatus.COMPLETED, FileStatus.ERROR)


def _holes(archive: Mapping[str, Any] | None) -> list[list[int]]:
    """The spans the recording lacks: what the assembly filled, else what the engine reported."""
    if not archive:
        return []
    return list(archive.get("holes_filled") or archive.get("holes") or [])


def is_incomplete(archive: Mapping[str, Any] | None) -> bool:
    """Whether the engine's recording is known to lack audio or could not be made."""
    if not archive:
        return False
    return bool(
        archive.get("assembly_error") or archive.get("complete") is False or _holes(archive)
    )


def missing_seconds(archive: Mapping[str, Any] | None) -> float | None:
    """Seconds of silence standing in for lost audio; ``None`` when no span is known."""
    holes = _holes(archive)
    if not holes:
        return None
    return sum(int(samples) for _, samples in holes) / SAMPLE_RATE


def is_assembling(
    state: str, end_reason: str | None, storage_path: str, archive: Mapping[str, Any] | None
) -> bool:
    """Whether the engine's segments are still being made into the file's recording.

    The session is over, the segments layout stored a report that lists audio (an unknown count
    gets the benefit, as ``EngineReport.recorded_audio`` does), no assembly refused it, and the
    file has no recording yet. The transcript draft is already saved, so the file reads
    ``COMPLETED`` with nothing to play; this is what tells the page why.
    """
    if state not in FINISHED_STATES or end_reason == "revoked" or storage_path:
        return False
    if not archive or archive.get("layout") != "segments" or archive.get("assembly_error"):
        return False
    return archive.get("segments") != 0


def recoverable(
    state: str,
    storage_path: str,
    file_uuid: str,
    archive: Mapping[str, Any] | None,
    file_status: FileStatus,
) -> bool:
    """Whether the browser's backup may become this session's recording.

    * Still on the engine (``open``, ``ending``): yes, the engine could not finish.
    * Over with no recording: yes (the assembly failed, or the engine never wrote one).
    * Over with the engine's own recording that is incomplete: yes, once no pipeline is reading
      it (owner decision O-4); the backup then replaces recording and transcript.
    * Anything else (``minted``, ``recovered``, a complete recording, a recording that is
      already somebody's upload): no.
    """
    if state in CONTROL_STATES:
        return state != "minted"
    if state not in FINISHED_STATES:
        return False
    if not storage_path:
        return True
    return (
        is_archive_key(file_uuid, storage_path)
        and is_incomplete(archive)
        and file_status in IDLE_STATUSES
    )


def describe(db: Session, user_id: int, media: MediaFile) -> LiveRecordingState | None:
    """The caller's finished live session of ``media``, as the file page needs it (one row read).

    ``None`` for a file that is not a live recording, a session that is not the caller's (the
    backup is the owner's) and one that is not over yet.
    """
    if not media.live:
        return None
    row = q.get_owned_session_of_file(db, user_id, int(media.id))
    if row is None or row.state not in FINISHED_STATES:
        return None
    archive = row.archive or {}
    return LiveRecordingState(
        session_uuid=row.uuid,
        incomplete=is_incomplete(archive),
        missing_s=missing_seconds(archive),
        assembly_failed=bool(archive.get("assembly_error")),
        assembling=is_assembling(
            str(row.state), row.end_reason, str(media.storage_path or ""), archive
        ),
        recoverable=recoverable(
            str(row.state), str(media.storage_path or ""), str(media.uuid), archive, media.status
        ),
    )
