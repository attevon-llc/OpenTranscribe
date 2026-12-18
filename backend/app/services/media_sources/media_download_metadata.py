"""Technical/basic file metadata extraction for downloaded media."""

import logging
from typing import Any

logger = logging.getLogger(__name__)


class MediaMetadataMixin:
    """File metadata helpers for MediaDownloadService."""

    def _extract_technical_metadata(self, storage_path: str) -> dict[str, Any]:
        """
        Probe the staged object in the engine and map it onto the MediaFile technical fields.

        The engine reads the object through a presigned URL, so the worker never downloads it
        again. Metadata is optional: a probe the engine cannot answer leaves the fields empty.

        Args:
            storage_path: Object key of the staged media

        Returns:
            Dictionary with technical metadata (empty when nothing could be probed)
        """
        from app.tasks.transcription.probe_metadata import technical_metadata

        return technical_metadata(storage_path)

    def _prepare_media_metadata(self, url: str, media_info: dict[str, Any]) -> dict[str, Any]:
        """
        Prepare media-specific metadata for storage.

        Args:
            url: Original media URL
            media_info: Information extracted from yt-dlp

        Returns:
            Dictionary with media metadata
        """
        # Detect the source platform dynamically
        source = media_info.get("extractor", "unknown").lower()

        # Build metadata with platform-agnostic keys plus platform-specific ones
        metadata = {
            "source": source,
            "original_url": url,
            "video_id": media_info.get("id"),
            "title": media_info.get("title"),
            "description": media_info.get("description"),
            "uploader": media_info.get("uploader"),
            "upload_date": media_info.get("upload_date"),
            "duration": media_info.get("duration"),
            "view_count": media_info.get("view_count"),
            "like_count": media_info.get("like_count"),
            "thumbnail": media_info.get("thumbnail"),
            "tags": media_info.get("tags", []),
            "categories": media_info.get("categories", []),
        }

        # Add YouTube-specific fields for backward compatibility
        if "youtube" in source:
            metadata.update(
                {
                    "youtube_id": media_info.get("id"),
                    "youtube_title": media_info.get("title"),
                    "youtube_description": media_info.get("description"),
                    "youtube_uploader": media_info.get("uploader"),
                    "youtube_upload_date": media_info.get("upload_date"),
                    "youtube_duration": media_info.get("duration"),
                    "youtube_view_count": media_info.get("view_count"),
                    "youtube_like_count": media_info.get("like_count"),
                    "youtube_thumbnail": media_info.get("thumbnail"),
                    "youtube_tags": media_info.get("tags", []),
                    "youtube_categories": media_info.get("categories", []),
                }
            )

        return metadata
