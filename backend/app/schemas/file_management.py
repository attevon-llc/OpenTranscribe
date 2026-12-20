"""Wire schemas of the stuck-file, recover, force-delete and stream-url responses."""

from typing import Literal

from pydantic import BaseModel
from pydantic import Field


class FileRecoveryResponse(BaseModel):
    """``POST /files/{file_uuid}/recover``."""

    message: str
    file_id: str = Field(description="The file's public UUID")
    new_status: str
    recovery_attempts: int | None = None


class FileForceDeleteResponse(BaseModel):
    """``DELETE /files/{file_uuid}/force``."""

    message: str
    file_uuid: str


class StuckFile(BaseModel):
    """One file that has sat in processing past the threshold."""

    uuid: str
    filename: str | None = None
    status: str
    active_task_id: str | None = None
    task_started_at: str | None = None
    task_last_update: str | None = None
    recovery_attempts: int | None = None


class StuckFilesResponse(BaseModel):
    """``GET /files/management/stuck``."""

    stuck_files: list[StuckFile]
    total_count: int = Field(description="Files on this page")
    threshold_hours: float
    next_cursor: str | None = Field(
        default=None, description="Pass as ``cursor`` for the next page; null on the last page"
    )


class StuckFilesRecoveryResponse(BaseModel):
    """``POST /files/management/cleanup-orphaned``: a bulk stuck-file recovery."""

    stuck_files_found: int
    recovered: int
    errors: list[str]
    dry_run: bool


class StreamUrlResponse(BaseModel):
    """``GET /files/{file_uuid}/stream-url``: a short-lived URL for a media file or thumbnail.

    ``playback``, ``delivery`` and ``mime`` describe media only; a thumbnail carries ``null``
    or omits them.
    """

    url: str
    expires_in: int
    content_type: str
    is_public: bool = False
    playback: str | None = None
    delivery: Literal["progressive", "hls"] | None = None
    mime: str | None = None


class StreamUrlPreparing(BaseModel):
    """The ``202`` answer while an audio-masked copy renders (``Retry-After`` is also sent)."""

    status: Literal["preparing"]
    playback: Literal["redacted"]
    forced: bool = Field(description="True when the mask is mandatory, false for an opt-in")
    retry_after: int
