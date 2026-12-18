"""File preparation for the speaker-attribute migration.

Provides the session-detached data classes and the DB + presigned-URL step that
``tasks/speaker_attribute_migration_task`` runs before it hands a file to the engine:
- SpeakerSnapshot / PreparedFile data classes
- File preparation (DB query + presigned URL generation)

No model runs here: embeddings and attributes come from ``ot-engine``.
"""

import datetime
import logging
from dataclasses import dataclass
from dataclasses import field
from typing import Any

from app.core.config import settings
from app.db.session_utils import session_scope

logger = logging.getLogger(__name__)


class PermanentFileError(Exception):
    """A file cannot be migrated and retrying will not help (issue #657, defect 5).

    Distinct from ``prepare_file`` returning ``None``, which means "this file
    legitimately has nothing to migrate" (no speakers, or speakers with no
    assigned segments) — a real skip that is correctly counted as processed.
    A missing MinIO object or a NULL ``storage_path`` is a FAILURE: the
    caller must route it to ``increment_processed(success=False)``/
    ``failed_files``, not silently count it as done. Before this, both cases
    returned ``None`` and were indistinguishable, so a permanently-missing
    file was retried forever and its 512-d voiceprint was silently orphaned by the
    eventual alias swap.
    """


@dataclass
class SpeakerSnapshot:
    """Plain-data snapshot of a Speaker, detached from any SQLAlchemy session."""

    id: int
    uuid: str
    name: str
    profile_id: int | None = None


@dataclass
class PreparedFile:
    """All data needed to process one file, fully detached from DB session.

    No audio data is stored — segments are extracted on-demand via
    ffmpeg seeking from the audio_source (presigned URL or local path).
    """

    file_uuid: str
    audio_source: str  # Presigned MinIO URL or local file path
    speakers: list[SpeakerSnapshot]
    speaker_segments: dict[int, list[dict[str, float]]]  # speaker_id → segments
    media_file_id: int
    user_id: int
    #: The track the file's speakers were heard on (``media_file.audio_stream_index``; None = first).
    audio_stream_index: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)  # Migration-specific data
    #: Tenant of the file (``media_file.organization_id``; None = personal). Every voiceprint
    #: document a writer builds from this file must carry it, or an organization's voiceprint
    #: reads as personal: the write backstop judges the wrong scope and a purge misses it.
    organization_id: int | None = None
    #: The object key of the recording in the media bucket (what the engine reads).
    storage_path: str = ""


def prepare_file(
    file_uuid: str,
    include_profile: bool = False,
) -> PreparedFile | None:
    """Prepare a file for processing: query DB + generate presigned URL.

    Returns PreparedFile (session-independent), or ``None`` for a legitimate
    skip (no speakers, or speakers with no assigned segments — nothing to
    migrate). Raises ``PermanentFileError`` — never returns ``None`` — for a
    real failure the caller must count as failed: no ``storage_path``, or
    the MinIO object is missing.

    Args:
        file_uuid: UUID of the media file.
        include_profile: If True, include speaker profile UUIDs in extra.
    """
    from app.models.speaker import Speaker
    from app.models.transcript_segment import TranscriptSegment
    from app.services.access.uuid_helpers import get_file_by_uuid

    with session_scope() as db:
        media_file = get_file_by_uuid(db, file_uuid)
        if not media_file:
            raise ValueError(f"Media file {file_uuid} not found")

        speakers = db.query(Speaker).filter(Speaker.media_file_id == media_file.id).all()
        if not speakers:
            return None

        # Build speaker → segments mapping
        segments = (
            db.query(TranscriptSegment)
            .filter(TranscriptSegment.media_file_id == media_file.id)
            .order_by(
                TranscriptSegment.start_time,
                TranscriptSegment.end_time,
                TranscriptSegment.id,
            )
            .all()
        )

        speaker_segments: dict[int, list[dict[str, float]]] = {}
        for seg in segments:
            if not seg.speaker_id:
                continue
            sid = int(seg.speaker_id)
            if sid not in speaker_segments:
                speaker_segments[sid] = []
            speaker_segments[sid].append(
                {
                    "start": float(seg.start_time),
                    "end": float(seg.end_time),
                }
            )

        # Snapshot speaker data
        speaker_snapshots = []
        extra: dict[str, Any] = {}
        speaker_profiles: dict[int, str | None] = {}

        for sp in speakers:
            snapshot = SpeakerSnapshot(
                id=int(sp.id),
                uuid=str(sp.uuid),
                name=str(sp.name),
                profile_id=int(sp.profile_id) if sp.profile_id else None,
            )
            speaker_snapshots.append(snapshot)
            if include_profile:
                profile_uuid = None
                if sp.profile_id and sp.profile:
                    profile_uuid = str(sp.profile.uuid)
                speaker_profiles[int(sp.id)] = profile_uuid

        if include_profile:
            extra["speaker_profiles"] = speaker_profiles

        storage_path = media_file.storage_path
        media_file_id = int(media_file.id)
        user_id = int(media_file.user_id)
        audio_stream_index = media_file.audio_stream_index
        organization_id = (
            int(media_file.organization_id) if media_file.organization_id is not None else None
        )

    # Guard: speakers exist but none have transcript segments
    if not speaker_segments:
        logger.info("%s has speakers but no assigned segments — skipping", file_uuid[:12])
        return None

    # Guard: NULL or empty storage_path — a FAILURE, not a skip: this file has
    # speakers/segments to migrate and cannot, ever, at this storage_path.
    if not storage_path:
        raise PermanentFileError(f"{file_uuid} has no storage_path")

    # Guard: check MinIO object exists — also a FAILURE for the same reason.
    from app.services.storage.client import minio_client

    try:
        minio_client.stat_object(settings.MEDIA_BUCKET_NAME, storage_path)
    except Exception as e:
        raise PermanentFileError(f"{file_uuid} MinIO object missing ({storage_path}): {e}") from e

    # Generate presigned URL — ffmpeg will seek directly into MinIO.
    #
    # Issue #657, defect 6: the lifetime is the deployment's real signing-credential
    # ceiling (PRESIGNED_URL_MAX_SECONDS, 6h default), not a flat 2h picked with no
    # relation to it.
    from app.services.storage.storage_backend import max_presigned_seconds

    audio_source = minio_client.presigned_get_object(
        bucket_name=settings.MEDIA_BUCKET_NAME,
        object_name=storage_path,
        expires=datetime.timedelta(seconds=max_presigned_seconds()),
    )

    return PreparedFile(
        file_uuid=file_uuid,
        audio_source=audio_source,
        speakers=speaker_snapshots,
        speaker_segments=speaker_segments,
        media_file_id=media_file_id,
        user_id=user_id,
        audio_stream_index=audio_stream_index,
        extra=extra,
        organization_id=organization_id,
        storage_path=str(storage_path),
    )
