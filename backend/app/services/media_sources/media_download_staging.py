"""Staging a URL import: fetch the media, probe it, store it and derive its thumbnail.

``MediaStagingMixin`` is the slow half of ``MediaDownloadService.process_media_url_sync``. It takes
no database session and opens none, so the caller's transaction is closed while a multi-gigabyte
file moves. ``apply_download_to_media_file`` is the short write phase that follows it.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any

from app.core.config import settings
from app.core.enums import FileStatus
from app.core.exceptions import InvalidInputError
from app.models.media import MediaFile
from app.services.files.file_status import set_media_file_status
from app.services.media_sources.media_download_formats import DEFAULT_DOWNLOAD_OPTIONS
from app.services.media_sources.media_download_formats import DownloadOptions
from app.services.media_sources.media_download_thumbnails import _get_thumbnail_with_fallback
from app.services.media_sources.protected_media_types import DownloadedMedia
from app.services.media_sources.protected_media_types import MediaRequest
from app.services.storage.objects import upload_file_tuned
from app.utils.media_types import guess_media_mime

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int, str], None]


def apply_download_to_media_file(
    media_file: MediaFile, staged: dict[str, Any], *, source_url: str
) -> None:
    """Write what staging produced onto the import's placeholder row (no commit).

    Args:
        media_file: The row created when the import was accepted.
        staged: The dictionary ``_download_and_stage_media`` returned.
        source_url: The URL the media was fetched from.
    """
    info = staged["media_info"]
    technical = staged["technical_metadata"]
    metadata = staged["media_metadata"]

    media_file.filename = info.get("title", staged["original_filename"])[:255]
    media_file.storage_path = staged["storage_path"]
    media_file.file_size = staged["file_size"]
    media_file.content_type = technical.get("content_type", "video/mp4")
    media_file.duration = technical.get("duration") or info.get("duration")
    set_media_file_status(media_file, FileStatus.PENDING)
    media_file.thumbnail_path = staged["thumbnail_path"]
    if staged["imohash_value"]:
        # Lets the server spot the same content arriving from a different URL.
        media_file.imohash = staged["imohash_value"]

    media_file.title = info.get("title")
    media_file.author = info.get("uploader")
    media_file.description = info.get("description")
    media_file.source_url = source_url
    media_file.metadata_raw = metadata
    media_file.metadata_important = metadata

    media_file.media_format = technical.get("format")
    media_file.codec = technical.get("video_codec")
    media_file.frame_rate = technical.get("frame_rate")
    media_file.resolution_width = technical.get("width")
    media_file.resolution_height = technical.get("height")
    media_file.audio_channels = technical.get("audio_channels")
    media_file.audio_sample_rate = technical.get("audio_sample_rate")


def _imohash_of(path: str, size: int, url: str, stage: Any) -> str | None:
    """Fingerprint the local file before the upload removes it; a failure is not fatal."""
    from app.services.files.imohash_service import compute_from_stream

    try:
        with stage("imohash"), Path(path).open("rb") as stream:
            return compute_from_stream(stream, size)
    except (OSError, ValueError) as exc:
        logger.warning("imohash compute failed for %s (non-fatal): %s", url, exc, exc_info=True)
        return None


class MediaStagingMixin:
    """The download-and-store half of a URL import, for ``MediaDownloadService``."""

    if TYPE_CHECKING:
        # Provided by the host service and the metadata mixin; declared for mypy.
        def extract_video_info(self, request: MediaRequest) -> dict[str, Any]:
            """Return the metadata of the requested video without downloading it."""

        def download_video(
            self,
            request: MediaRequest,
            directory: str,
            progress_callback: ProgressCallback | None = None,
            quality: DownloadOptions = ...,
        ) -> DownloadedMedia:
            """Download the requested video and return its metadata."""

        def _extract_technical_metadata(self, storage_path: str) -> dict[str, Any]: ...

        def _prepare_media_metadata(self, url: str, info: dict[str, Any]) -> dict[str, Any]: ...

    def _download_and_stage_media(
        self,
        request: MediaRequest,
        *,
        file_id: int,
        progress_callback: ProgressCallback | None = None,
        quality: DownloadOptions = DEFAULT_DOWNLOAD_OPTIONS,
        benchmark_task_id: str | None = None,
    ) -> dict[str, Any]:
        """Download a media URL and stage it in object storage.

        Takes no DB session and opens none: it runs with the caller's transaction closed.

        Args:
            request: What to download and for whom; ``user_id`` namespaces the storage key.
            file_id: Internal media file id, used for thumbnail naming.
            progress_callback: Optional ``(percent, message)`` callback.
            quality: yt-dlp quality choices.
            benchmark_task_id: Optional task id for per-stage timing markers.

        Returns:
            Plain data for the write phase: ``media_info``, ``media_metadata``,
            ``technical_metadata``, ``storage_path``, ``file_size``, ``thumbnail_path``,
            ``original_filename`` and ``imohash_value``.

        Raises:
            InvalidInputError: If the media has no id.
        """
        from app.utils import benchmark_timing

        def stage(name: str) -> Any:
            return benchmark_timing.stage(benchmark_task_id, name)

        def report(percent: int, message: str) -> None:
            if progress_callback:
                progress_callback(percent, message)

        info = self.extract_video_info(request)
        if not info.get("id"):
            raise InvalidInputError("Could not extract video ID from URL")

        # Under TEMP_DIR so the non-root container user can write to it.
        work_dir = tempfile.mkdtemp(prefix="media_download_", dir=str(settings.TEMP_DIR))
        try:
            report(15, "Preparing for download...")
            with stage("url_download"):
                downloaded = self.download_video(request, work_dir, progress_callback, quality)
            report(65, "Video downloaded, processing metadata...")

            size = Path(downloaded.file_path).stat().st_size

            report(75, "Uploading to storage...")
            storage_path = (
                f"media/{request.user_id}/{uuid.uuid4()}{Path(downloaded.file_path).suffix}"
            )
            content_type = guess_media_mime(downloaded.file_path) or "video/mp4"
            imohash = _imohash_of(downloaded.file_path, size, request.url, stage)
            with stage("minio_put"), Path(downloaded.file_path).open("rb") as source:
                upload_file_tuned(
                    file_content=source,
                    file_size=size,
                    object_name=storage_path,
                    content_type=content_type,
                )
            technical = {
                "content_type": content_type,
                **self._extract_technical_metadata(storage_path),
            }

            report(85, "Processing thumbnails...")
            # A thumbnail URL from the source is fetched inline (one small GET); the costly
            # frame-extraction fallback is deferred to a task.
            with stage("thumbnail"):
                thumbnail_path = _get_thumbnail_with_fallback(
                    info,
                    int(request.user_id) if request.user_id is not None else 0,
                    file_id,
                    storage_path,
                )

            return {
                "media_info": info,
                "media_metadata": self._prepare_media_metadata(request.url, info),
                "technical_metadata": technical,
                "storage_path": storage_path,
                "file_size": size,
                "thumbnail_path": thumbnail_path,
                "original_filename": downloaded.filename,
                "imohash_value": imohash,
            }
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)
