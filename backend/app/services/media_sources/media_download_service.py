"""Fetching media from a URL: who handles it, and how an import is carried out.

``MediaDownloadService`` decides how a URL is read. A site that needs a login is served by the
first protected-media provider that claims it (``protected_media_providers``); everything else
goes to yt-dlp (``media_download_ytdlp``, 1800+ platforms). Storing the result is
``media_download_staging``, playlists are ``media_download_playlist``.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from app.core.exceptions import InvalidInputError
from app.models.media import MediaFile
from app.models.user import User
from app.services.media_sources import media_download_ytdlp
from app.services.media_sources.media_download_formats import DEFAULT_DOWNLOAD_OPTIONS
from app.services.media_sources.media_download_formats import DownloadOptions
from app.services.media_sources.media_download_metadata import MediaMetadataMixin
from app.services.media_sources.media_download_playlist import PlaylistMixin
from app.services.media_sources.media_download_staging import MediaStagingMixin
from app.services.media_sources.media_download_staging import apply_download_to_media_file
from app.services.media_sources.protected_media_providers import registry
from app.services.media_sources.protected_media_types import DownloadedMedia
from app.services.media_sources.protected_media_types import MediaCredentials
from app.services.media_sources.protected_media_types import MediaRequest
from app.services.organizations.tenant_limits import effective_upload_ceiling
from app.utils.url_validation import is_safe_url

logger = logging.getLogger(__name__)

# Generic URL pattern - accepts any HTTP/HTTPS URL
GENERIC_URL_PATTERN = re.compile(r"^https?://.+$")

# YouTube URL validation regex - supports both videos and playlists
YOUTUBE_URL_PATTERN = re.compile(
    r"^https?://(www\.)?(youtube\.com/(watch\?v=|embed/|v/|playlist\?list=)|youtu\.be/)[\w\-_]+.*$"
)

# YouTube playlist URL validation regex
YOUTUBE_PLAYLIST_PATTERN = re.compile(
    r"^https?://(www\.)?youtube\.com/playlist\?list=([\w\-_]+).*$"
)

_INVALID_URL = "Invalid URL. Please enter a valid HTTP or HTTPS URL."


class MediaDownloadService(PlaylistMixin, MediaMetadataMixin, MediaStagingMixin):
    """Fetch media and its metadata from a URL."""

    def is_valid_media_url(self, url: str) -> bool:
        """True for an http(s) URL that is safe to fetch.

        Blocks private addresses, localhost and cloud metadata endpoints (SSRF).
        """
        if not GENERIC_URL_PATTERN.match(url.strip()):
            return False
        safe, reason = is_safe_url(url)
        if not safe:
            logger.warning("SSRF blocked: %s for URL: %s", reason, url[:200])
        return safe

    def is_playlist_url(self, url: str) -> bool:
        """True for a YouTube playlist URL, False for a single video."""
        return bool(YOUTUBE_PLAYLIST_PATTERN.match(url.strip()))

    def extract_video_info(self, request: MediaRequest) -> dict[str, Any]:
        """Read a URL's metadata without downloading.

        The request's login is used only when a protected-media provider claims the URL.

        Raises:
            InvalidInputError: If the metadata cannot be read.
        """
        provider = registry.provider_for(request)
        if provider is not None:
            return provider.extract_info(request)
        return media_download_ytdlp.read_info(request.url)

    def download_video(
        self,
        request: MediaRequest,
        directory: str,
        progress_callback: Callable[[int, str], None] | None = None,
        quality: DownloadOptions = DEFAULT_DOWNLOAD_OPTIONS,
    ) -> DownloadedMedia:
        """Download a media URL into ``directory``.

        A protected-media provider that claims the URL downloads it with the request's login;
        ``quality`` applies to yt-dlp only.

        Raises:
            InvalidInputError: If the URL is refused or the download fails.
            OperationFailedError: On an unexpected download failure.
        """
        # Checked again at fetch time: the submission-time check ran in the request handler, but
        # the download runs later on a worker, and a submitter who controls the domain can
        # repoint DNS in between. This narrows that window; it cannot close a rebind that
        # happens inside yt-dlp's own connect, which needs egress rules on the worker network.
        if not self.is_valid_media_url(request.url):
            raise InvalidInputError(_INVALID_URL)

        provider = registry.provider_for(request)
        if provider is not None:
            return provider.download(request, directory, progress_callback)
        return media_download_ytdlp.download(
            request.url,
            directory,
            progress_callback,
            quality,
            max_bytes=effective_upload_ceiling(request.organization_id).max_bytes,
        )

    def process_media_url_sync(
        self,
        url: str,
        db: Session,
        user: User,
        media_file: MediaFile,
        progress_callback: Callable[[int, str], None] | None = None,
        credentials: MediaCredentials | None = None,
        quality: DownloadOptions = DEFAULT_DOWNLOAD_OPTIONS,
        benchmark_task_id: str | None = None,
    ) -> MediaFile:
        """Download a media URL and fill the placeholder ``media_file`` from it.

        Args:
            url: Media URL to process.
            db: Database session.
            user: User requesting the import.
            media_file: Pre-created MediaFile to update.
            progress_callback: Optional ``(percent, message)`` callback.
            credentials: Optional site login for a protected-media provider.
            quality: yt-dlp quality choices.
            benchmark_task_id: Task id minted upstream so per-stage timing markers join the
                downstream pipeline's ``benchmark:{task_id}`` hash. No-op when falsy or when
                ``ENABLE_BENCHMARK_TIMING`` is off.

        Returns:
            The updated MediaFile.

        Raises:
            InvalidInputError: If the URL is refused.
        """
        from app.utils import benchmark_timing

        if not self.is_valid_media_url(url):
            raise InvalidInputError("Invalid media URL")

        # Read the two ids the download needs, then end the caller's transaction: a download
        # plus a multi-gigabyte upload used to run with it open, holding ACCESS SHARE on
        # media_file for the whole import (app/tasks/CLAUDE.md). This method commits below
        # anyway, so no caller relies on work staying pending.
        user_id = int(user.id) if user else None
        file_id = int(media_file.id)
        db.commit()

        staged = self._download_and_stage_media(
            MediaRequest(
                url=url,
                user_id=user_id,
                credentials=credentials,
                organization_id=media_file.organization_id,
            ),
            file_id=file_id,
            progress_callback=progress_callback,
            quality=quality,
            benchmark_task_id=benchmark_task_id,
        )

        if progress_callback:
            progress_callback(95, "Finalizing and updating database...")

        apply_download_to_media_file(media_file, staged, source_url=url)
        with benchmark_timing.stage(benchmark_task_id, "db_commit"):
            db.commit()
            db.refresh(media_file)

        benchmark_timing.set_context(
            benchmark_task_id,
            {
                "file_size_bytes": int(staged["file_size"]) if staged["file_size"] else 0,
                "content_type": staged["technical_metadata"].get("content_type") or "",
            },
        )
        logger.info("Updated MediaFile record %s for media video", media_file.id)
        return media_file
