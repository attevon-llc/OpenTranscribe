"""Thumbnail URL resolution, fetch and fallback generation for downloaded media."""

import io
import logging
from typing import Any

import requests

from app.services.storage.minio_service import upload_file
from app.utils.bounded_transfer import TransferBudget
from app.utils.bounded_transfer import iter_bounded
from app.utils.url_validation import pinned_requests_session
from app.utils.url_validation import resolve_pinned_target

logger = logging.getLogger(__name__)

_MAX_THUMBNAIL_BYTES = 5 * 1024 * 1024  # a cover image; the URL is remote metadata
_THUMBNAIL_DEADLINE_SECONDS = 60.0


def _resolve_thumbnail_url(media_info: dict[str, Any]) -> str | None:
    """
    Resolve the best thumbnail URL from media metadata.

    Args:
        media_info: Media metadata from yt-dlp

    Returns:
        Best available thumbnail URL or None
    """
    thumbnails = media_info.get("thumbnails", [])

    # Fallback to single thumbnail URL if no thumbnails list
    if not thumbnails:
        return media_info.get("thumbnail")

    # Find the highest quality thumbnail
    max_width = 0
    thumbnail_url: str | None = None
    for thumb in thumbnails:
        width = thumb.get("width", 0)
        if width > max_width and thumb.get("url"):
            max_width = width
            thumbnail_url = thumb["url"]

    if thumbnail_url:
        return thumbnail_url

    # Fallback to standard YouTube thumbnail URLs if it's a YouTube video
    return _get_fallback_thumbnail_url(media_info.get("id"), media_info.get("extractor", ""))


def _get_fallback_thumbnail_url(video_id: str | None, extractor: str) -> str | None:
    """
    Try standard thumbnail URLs as fallback for known platforms.

    Args:
        video_id: Video ID
        extractor: Platform extractor name

    Returns:
        Working thumbnail URL or None
    """
    if not video_id:
        return None

    # YouTube-specific fallback URLs
    if "youtube" in extractor.lower():
        potential_urls = [
            f"https://img.youtube.com/vi/{video_id}/maxresdefault.jpg",
            f"https://img.youtube.com/vi/{video_id}/hqdefault.jpg",
            f"https://img.youtube.com/vi/{video_id}/mqdefault.jpg",
        ]

        for test_url in potential_urls:
            try:
                response = requests.head(test_url, timeout=10)
                if response.status_code == 200:
                    return test_url
            except requests.exceptions.RequestException as e:
                logger.debug(f"Thumbnail URL test failed for {test_url}: {e}")

    return None


def _download_media_thumbnail_sync(
    media_info: dict[str, Any], user_id: int, media_file_id: int
) -> str | None:
    """
    Download media thumbnail and upload to storage (synchronous version).

    The object is keyed by the media file, never by the source video, so two imports of the
    same video own two distinct objects and a purge of one cannot touch the other's.

    Args:
        media_info: Media metadata from yt-dlp
        user_id: User ID for storage path
        media_file_id: The importing ``MediaFile`` row's id (part of the storage key)

    Returns:
        Storage path of uploaded thumbnail or None if failed
    """
    try:
        thumbnail_url = _resolve_thumbnail_url(media_info)

        if not thumbnail_url:
            logger.warning("No thumbnail URL found in media metadata")
            return None

        # `is_valid_media_url` only validates the SUBMITTED page URL — this is yt-dlp's
        # EXTRACTED metadata for that page, which the page (via a generic extractor) can
        # point at an arbitrary internal/link-local target. The address checked is the
        # address dialled, and a redirect is not followed: a pin covers one hop.
        target, reason = resolve_pinned_target(thumbnail_url)
        if target is None:
            logger.warning("SSRF blocked: %s for thumbnail URL: %s", reason, thumbnail_url[:200])
            return None

        budget = TransferBudget(_MAX_THUMBNAIL_BYTES, _THUMBNAIL_DEADLINE_SECONDS)
        with (
            pinned_requests_session(target) as session,
            session.get(
                target.url,
                headers=target.headers,
                timeout=30,
                allow_redirects=False,
                stream=True,
            ) as response,
        ):
            if response.status_code != 200:
                logger.warning(
                    "Thumbnail fetch returned HTTP %s for: %s",
                    response.status_code,
                    thumbnail_url[:200],
                )
                return None
            # The URL comes from remote metadata: bound what it can make us buffer.
            thumbnail_data = b"".join(iter_bounded(response.iter_content(chunk_size=65536), budget))

        if not thumbnail_data:
            logger.warning("Empty thumbnail data received")
            return None

        # Generate storage path and upload
        storage_path = f"user_{user_id}/file_{media_file_id}/thumbnail.jpg"

        upload_file(
            file_content=io.BytesIO(thumbnail_data),
            file_size=len(thumbnail_data),
            object_name=storage_path,
            content_type="image/jpeg",
        )

        logger.info(f"Successfully downloaded and uploaded media thumbnail: {storage_path}")
        return storage_path

    except Exception as e:  # thumbnail is optional; the caller falls back to ffmpeg
        logger.exception(f"Error downloading media thumbnail: {e}")
        return None


def _get_thumbnail_with_fallback(
    media_info: dict[str, Any],
    user_id: int,
    media_file_id: int,
    storage_path: str,
) -> str | None:
    """Get the source-supplied thumbnail (cheap HTTP GET) or queue the engine's frame thumbnail.

    The source thumbnail pull is attempted inline because it's a single ~60 KB request to the
    upstream CDN, faster than a Celery round trip. When it fails, ``generate_thumbnail_task``
    is queued: the engine draws a frame from the stored object (``MediaService.Thumbnail``), so the
    download worker never decodes video.

    Args:
        media_info: yt-dlp metadata dict (contains ``thumbnail`` URL if any).
        user_id: Owner user ID.
        media_file_id: Media file integer ID.
        storage_path: The stored object the task draws the frame from.

    Returns:
        Thumbnail storage path when the source-supplied thumbnail succeeded, or None when the
        frame thumbnail was queued (or could not be).
    """
    try:
        thumbnail_path = _download_media_thumbnail_sync(media_info, user_id, media_file_id)
        if thumbnail_path:
            logger.debug(f"Successfully downloaded media thumbnail: {thumbnail_path}")
            return thumbnail_path
        logger.warning("Failed to download media thumbnail, will generate from video")
    except Exception as e:  # falls through to the queued thumbnail below
        logger.exception(f"Error downloading media thumbnail: {e}")

    try:
        from app.tasks.media.thumbnail import generate_thumbnail_task

        generate_thumbnail_task.delay(
            file_id=media_file_id,
            user_id=user_id,
            storage_path=storage_path,
        )
        logger.info(
            f"Queued the engine thumbnail for media_file {media_file_id} (object={storage_path})"
        )
    except Exception as dispatch_err:  # no thumbnail is not fatal to the ingest
        logger.warning(
            f"Thumbnail dispatch failed for {media_file_id}: {dispatch_err}", exc_info=True
        )
    return None
