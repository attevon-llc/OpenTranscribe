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
from app.services import media_download_ytdlp
from app.services.media_download_metadata import MediaMetadataMixin
from app.services.media_download_playlist import PlaylistMixin
from app.services.media_download_staging import MediaStagingMixin
from app.services.media_download_staging import apply_download_to_media_file
from app.services.protected_media_protocol import ProtectedMediaProvider
from app.services.protected_media_providers import get_protected_media_providers
from app.services.protected_media_types import DownloadedMedia
from app.services.protected_media_types import MediaCredentials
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

    def _get_protected_provider(
        self, url: str, user_id: int | None = None
    ) -> ProtectedMediaProvider | None:
        """The protected-media provider that claims ``url``, or None.

        Providers are asked in registry order and the first claim wins. A provider that fails
        while deciding is logged and treated as declining, so one broken plugin cannot block
        the others or the yt-dlp fallback.
        """
        for candidate in get_protected_media_providers():
            try:
                if candidate.can_handle(url, user_id=user_id):
                    return candidate
            except Exception as exc:
                logger.warning(
                    "Ignoring protected-media provider %s for %s after an error: %s",
                    type(candidate).__name__,
                    url,
                    exc,
                    exc_info=True,
                )
        return None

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

    def extract_video_info(
        self,
        url: str,
        credentials: MediaCredentials | None = None,
        user_id: int | None = None,
    ) -> dict[str, Any]:
        """Read a URL's metadata without downloading.

        Args:
            url: Media URL.
            credentials: Site login, used only when a protected-media provider claims the URL.
            user_id: The requesting user, so providers can resolve per-user sources.

        Raises:
            InvalidInputError: If the metadata cannot be read.
        """
        provider = self._get_protected_provider(url, user_id=user_id)
        if provider is not None:
            return provider.extract_info(url, credentials=credentials, user_id=user_id)
        return media_download_ytdlp.read_info(url)

    def download_video(
        self,
        url: str,
        output_path: str,
        progress_callback: Callable[[int, str], None] | None = None,
        credentials: MediaCredentials | None = None,
        video_quality: str = "best",
        audio_only: bool = False,
        audio_quality: str = "best",
        user_id: int | None = None,
    ) -> DownloadedMedia:
        """Download a media URL into ``output_path``.

        A protected-media provider that claims the URL downloads it with ``credentials``; the
        quality options apply to yt-dlp only.

        Raises:
            InvalidInputError: If the URL is refused or the download fails.
            OperationFailedError: On an unexpected download failure.
        """
        # Checked again at fetch time: the submission-time check ran in the request handler, but
        # the download runs later on a worker, and a submitter who controls the domain can
        # repoint DNS in between. This narrows that window; it cannot close a rebind that
        # happens inside yt-dlp's own connect, which needs egress rules on the worker network.
        if not self.is_valid_media_url(url):
            raise InvalidInputError(_INVALID_URL)

        provider = self._get_protected_provider(url, user_id=user_id)
        if provider is not None:
            return provider.download(
                url,
                output_path,
                progress_callback=progress_callback,
                credentials=credentials,
                user_id=user_id,
            )
        return media_download_ytdlp.download(
            url, output_path, progress_callback, video_quality, audio_only, audio_quality
        )

    def process_media_url_sync(
        self,
        url: str,
        db: Session,
        user: User,
        media_file: MediaFile,
        progress_callback: Callable[[int, str], None] | None = None,
        credentials: MediaCredentials | None = None,
        video_quality: str = "best",
        audio_only: bool = False,
        audio_quality: str = "best",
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
            video_quality: yt-dlp video quality selector.
            audio_only: Download audio only.
            audio_quality: yt-dlp audio quality selector.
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
            url=url,
            user_id=user_id,
            file_id=file_id,
            progress_callback=progress_callback,
            credentials=credentials,
            video_quality=video_quality,
            audio_only=audio_only,
            audio_quality=audio_quality,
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
