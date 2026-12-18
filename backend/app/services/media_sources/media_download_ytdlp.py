"""yt-dlp lookups and downloads for public media URLs.

Everything here talks to yt-dlp and nothing else: URL validation, provider routing and storage
belong to ``media_download_service``. A failure is logged with its traceback and surfaces as a
fixed sentence, because the raw yt-dlp message can carry cookie paths, config paths or the URL
itself (#859).
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yt_dlp

from app.core.config import settings
from app.core.exceptions import InvalidInputError
from app.core.exceptions import OperationFailedError
from app.services.media_sources.media_download_formats import DEFAULT_DOWNLOAD_OPTIONS
from app.services.media_sources.media_download_formats import YOUTUBE_EXTRACTOR_ARGS
from app.services.media_sources.media_download_formats import YT_DLP_BASE_OPTS
from app.services.media_sources.media_download_formats import DownloadOptions
from app.services.media_sources.media_download_formats import _build_yt_dlp_format_string
from app.services.media_sources.media_download_formats import _select_quality_from_available_formats
from app.services.media_sources.protected_media_types import DownloadedMedia

logger = logging.getLogger(__name__)

_MAX_VIDEO_SECONDS = 4 * 60 * 60  # longer media is fetched as audio only
_AUDIO_ONLY_FORMAT = "bestaudio[ext=m4a]/bestaudio"
# yt-dlp's in-progress files: a download that is still (or no longer) being written.
_UNFINISHED_SUFFIXES = (".part", ".ytdl", ".tmp", ".temp")
_UNFINISHED_MARKER = ".temp."
_PROGRESS_START = 20
_PROGRESS_SPAN = 40
_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "DNT": "1",
    "Sec-Fetch-Mode": "navigate",
}
_VIDEO_POSTPROCESSORS = [
    # Our format selection already picks H.264 + AAC, so a remux is enough; no re-encode.
    {"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"},
    {"key": "FFmpegMetadata", "add_metadata": True},
]
_AUDIO_POSTPROCESSORS = [{"key": "FFmpegExtractAudio", "preferredcodec": "m4a"}]


def read_info(url: str) -> dict[str, Any]:
    """Look up a URL's metadata with yt-dlp, without downloading.

    Raises:
        InvalidInputError: If yt-dlp cannot read the URL.
    """
    options = {
        **YT_DLP_BASE_OPTS,
        "quiet": True,
        "no_warnings": True,
        "extract_flat": False,
        "extractor_args": YOUTUBE_EXTRACTOR_ARGS,
    }
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:
        logger.exception("Error extracting video info from %s", url)
        raise InvalidInputError("Could not read information for that media URL.") from exc
    if not isinstance(info, dict):
        raise InvalidInputError("Could not read information for that media URL.")
    return info


def download(
    url: str,
    directory: str,
    progress_callback: Callable[[int, str], None] | None = None,
    quality: DownloadOptions = DEFAULT_DOWNLOAD_OPTIONS,
    *,
    max_bytes: int | None = None,
) -> DownloadedMedia:
    """Download ``url`` into ``directory`` as MP4 (or M4A for audio only).

    ``max_bytes`` is the tenant's byte ceiling, handed to yt-dlp as ``max_filesize``.

    The quality choice is refined after a metadata pass, so the requested quality cascades to the
    best format the media really offers. Media longer than four hours is fetched as audio only.

    Raises:
        InvalidInputError: If yt-dlp refuses the URL or the download.
        OperationFailedError: On any other failure.
    """
    options = _download_options(directory, quality, max_bytes)
    if progress_callback:
        options["progress_hooks"] = [_progress_hook(progress_callback)]
    _apply_cookies(options)

    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)

        format_spec, description = _select_quality_from_available_formats(
            info.get("formats", []),
            quality.video_quality,
            quality.audio_only,
            quality.audio_quality,
        )
        logger.info("Quality selection for %s: %s", url, description)
        options["format"] = format_spec

        duration = info.get("duration")
        if duration and duration > _MAX_VIDEO_SECONDS:
            logger.warning(
                "Duration %.0fs exceeds the 4 hour limit; downloading audio only for %s",
                duration,
                url,
            )
            options.update(_audio_only_options())

        with yt_dlp.YoutubeDL(options) as ydl:
            ydl.download([url])

        clean_title = re.sub(r"[^\w\-_\.]", "_", info.get("title", "video"))[:100]
        path = _find_downloaded_file(directory, clean_title, info.get("ext", "mp4"))
        return DownloadedMedia(file_path=path, filename=os.path.basename(path), info=info)
    except yt_dlp.DownloadError as exc:
        logger.exception("yt-dlp download error for %s", url)
        raise InvalidInputError("The media could not be downloaded from that URL.") from exc
    except Exception as exc:
        logger.exception("Unexpected error downloading %s", url)
        raise OperationFailedError("The media download failed.") from exc


def _download_options(
    directory: str, quality: DownloadOptions, max_bytes: int | None
) -> dict[str, Any]:
    options: dict[str, Any] = {
        **YT_DLP_BASE_OPTS,
        "format": _build_yt_dlp_format_string(
            quality.video_quality, quality.audio_only, quality.audio_quality
        ),
        "outtmpl": os.path.join(directory, "%(title)s.%(ext)s"),
        "restrictfilenames": True,
        "no_warnings": True,
        "ignoreerrors": False,
        "no_playlist": True,
        "merge_output_format": "mp4",
        "cachedir": str(settings.TEMP_DIR / "yt-dlp-cache"),
        "paths": {"temp": directory},
        "extractor_args": YOUTUBE_EXTRACTOR_ARGS,
        "http_headers": _BROWSER_HEADERS,
        "postprocessors": _VIDEO_POSTPROCESSORS,
    }
    if max_bytes is not None:
        options["max_filesize"] = max_bytes
    if quality.audio_only:
        options.update(_audio_only_options(format_spec=False))
    return options


def _audio_only_options(*, format_spec: bool = True) -> dict[str, Any]:
    options: dict[str, Any] = {
        "merge_output_format": "m4a",
        "postprocessors": _AUDIO_POSTPROCESSORS,
    }
    if format_spec:
        options["format"] = _AUDIO_ONLY_FORMAT
    return options


def _progress_hook(callback: Callable[[int, str], None]) -> Callable[[dict[str, Any]], None]:
    """Map yt-dlp's byte counters onto the 20-60 % band of the import's progress."""

    def hook(status: dict[str, Any]) -> None:
        if status.get("status") != "downloading":
            return
        total = status.get("total_bytes") or status.get("total_bytes_estimate")
        if total and total > 0:
            done = status.get("downloaded_bytes", 0)
            percent = min(int(done / total * _PROGRESS_SPAN) + _PROGRESS_START, 60)
            callback(percent, "Downloading video...")

    return hook


def _apply_cookies(options: dict[str, Any]) -> None:
    """Pass the operator's cookies to yt-dlp for sign-in-gated media."""
    cookie_file = settings.YOUTUBE_COOKIE_FILE
    if cookie_file and os.path.exists(cookie_file):
        options["cookiefile"] = cookie_file
        logger.info("Using cookie file: %s", cookie_file)
    elif settings.YOUTUBE_COOKIE_BROWSER:
        options["cookiesfrombrowser"] = (settings.YOUTUBE_COOKIE_BROWSER, None, None, None)
        logger.info("Using cookies from browser: %s", settings.YOUTUBE_COOKIE_BROWSER)


def _find_downloaded_file(directory: str, clean_title: str, ext: str) -> str:
    """The file yt-dlp wrote: the expected name, else the largest finished file in ``directory``.

    The expected name is rebuilt from the title and can differ from what yt-dlp's
    ``restrictfilenames`` produced (non-ASCII titles), and the extension depends on the
    post-processor (``.m4a`` for audio only), so the directory is scanned rather than matched
    against a list of suffixes. In-progress files are never returned.

    Raises:
        FileNotFoundError: If the directory holds no finished file.
    """
    expected = Path(directory) / f"{clean_title}.{ext}"
    if expected.exists():
        return str(expected)
    finished = [
        entry
        for entry in Path(directory).iterdir()
        if entry.is_file()
        and not entry.name.lower().endswith(_UNFINISHED_SUFFIXES)
        and _UNFINISHED_MARKER not in entry.name.lower()
    ]
    if not finished:
        raise FileNotFoundError("Downloaded file not found")
    return str(max(finished, key=lambda entry: entry.stat().st_size))
