"""File-level fields stamped on every search document of one media file."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING
from typing import TypedDict

from app.services.search.availability_field import AVAILABILITY_FIELD
from app.utils.language import normalize_language

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.models.media import MediaFile


class ChunkIndexFields(TypedDict):
    """The file-level keyword arguments of ``TranscriptIndexingService.index_transcript_chunks``."""

    title: str
    tags: list[str]
    upload_time: str | None
    language: str
    content_type: str
    duration: float | None
    file_size: int | None
    collection_ids: list[int]
    accessible_user_ids: list[int]
    organization_id: int | None
    availability: str


@dataclass(frozen=True, slots=True)
class FileIndexMetadata:
    """Snapshot of a file's index-relevant state, safe to use after the session closes.

    ``upload_time`` is an ISO string (the container's own creation date wins over
    the upload time) and ``organization_id`` is None for a personal file.
    ``availability`` is the value every document of the file is stamped with.
    """

    title: str
    tag_names: tuple[str, ...]
    upload_time: str | None
    language: str
    content_type: str
    duration: float | None
    file_size: int | None
    collection_ids: tuple[int, ...]
    accessible_user_ids: tuple[int, ...]
    organization_id: int | None
    availability: str

    @classmethod
    def from_media_file(cls, db: Session, media_file: MediaFile) -> FileIndexMetadata:
        """Read the snapshot while the session that loaded ``media_file`` is open.

        Tag names come from the ``file_tags`` association rows because the model
        exposes no direct ``tags`` relationship.
        """
        from app.services.access.permission_service import PermissionService
        from app.services.files.file_availability import index_availability

        file_id = int(media_file.id)
        when = media_file.creation_date or media_file.upload_time
        return cls(
            title=media_file.title or media_file.filename or f"File {file_id}",
            tag_names=tuple(link.tag.name for link in media_file.file_tags if link.tag),
            upload_time=when.isoformat() if when else None,
            language=normalize_language(media_file.language) or media_file.language or "en",
            content_type=media_file.content_type or "",
            duration=media_file.duration,
            file_size=media_file.file_size,
            collection_ids=tuple(int(m.collection_id) for m in media_file.collection_memberships),
            accessible_user_ids=tuple(PermissionService.get_users_with_file_access(db, file_id)),
            organization_id=media_file.organization_id,
            availability=index_availability(media_file),
        )

    def chunk_fields(self) -> ChunkIndexFields:
        """The fields to splat into ``index_transcript_chunks``."""
        return {
            "title": self.title,
            "tags": list(self.tag_names),
            "upload_time": self.upload_time,
            "language": self.language,
            "content_type": self.content_type,
            "duration": self.duration,
            "file_size": self.file_size,
            "collection_ids": list(self.collection_ids),
            "accessible_user_ids": list(self.accessible_user_ids),
            "organization_id": self.organization_id,
            "availability": self.availability,
        }

    def plane_metadata(
        self,
        *,
        user_id: int,
        indexed_at: str | None,
        embedding_model: str | None,
        fallback_readers: bool = False,
    ) -> dict[str, object]:
        """The ``base_metadata`` mapping the digest and summary planes expect.

        ``fallback_readers`` substitutes the owner when no reader set resolved.
        ``organization_id`` is left out entirely for a personal file.
        """
        readers = list(self.accessible_user_ids)
        if fallback_readers and not readers:
            readers = [user_id]
        fields: dict[str, object] = {
            "user_id": user_id,
            "title": self.title,
            "tags": list(self.tag_names),
            "upload_time": self.upload_time,
            "language": self.language,
            "content_type": self.content_type,
            "duration": self.duration,
            "file_size": self.file_size,
            "collection_ids": list(self.collection_ids),
            "accessible_user_ids": readers,
            AVAILABILITY_FIELD: self.availability,
            "indexed_at": indexed_at,
            "embedding_model": embedding_model,
        }
        if self.organization_id is not None:
            fields["organization_id"] = self.organization_id
        return fields
