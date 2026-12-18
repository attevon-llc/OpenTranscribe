"""Thumbnail streaming responses and file-existence checks."""

import hashlib
import io
import logging

from fastapi import HTTPException
from fastapi import status
from fastapi.responses import StreamingResponse

from app.api.error_handlers import ErrorHandler
from app.core.env import env_bool
from app.core.exceptions import DomainError
from app.models.media import MediaFile
from app.services.storage.objects import download_file
from app.utils.content_disposition import attachment_header

logger = logging.getLogger(__name__)


def validate_file_exists(db_file: MediaFile) -> None:
    """Validate that a file exists and has storage path.

    Args:
        db_file: MediaFile object

    Raises:
        HTTPException: If file doesn't exist or isn't available
    """
    if not db_file:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")

    if not db_file.storage_path:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not available")


def get_thumbnail_streaming_response(db_file: MediaFile) -> StreamingResponse:
    """Get streaming response for a thumbnail image.

    Supports both WebP and JPEG thumbnails with ETag-based caching.

    Args:
        db_file: MediaFile object

    Returns:
        StreamingResponse for thumbnail image

    Raises:
        HTTPException: If thumbnail doesn't exist or can't be retrieved
    """
    if not db_file.thumbnail_path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Thumbnail not available for this file",
        )

    # Detect format from path extension
    thumbnail_path = str(db_file.thumbnail_path)
    if thumbnail_path.endswith(".webp"):
        media_type = "image/webp"
        ext = "webp"
    else:
        media_type = "image/jpeg"
        ext = "jpg"

    # Use private caching for private files (OWASP recommendation)
    is_public = getattr(db_file, "is_public", False)
    cache_control = (
        "public, max-age=86400, must-revalidate" if is_public else "private, no-store, max-age=0"
    )

    if env_bool("SKIP_S3"):
        # Mirror production security headers so they remain testable in SKIP_S3 mode.
        return StreamingResponse(
            content=io.BytesIO(b"Mock thumbnail content"),
            media_type=media_type,
            headers={
                "Cache-Control": cache_control,
                "X-Content-Type-Options": "nosniff",
            },
        )

    try:
        # download_file returns a tuple of (BytesIO, content_length, content_type)
        thumbnail_io, content_length, _ = download_file(thumbnail_path)

        # Generate ETag from thumbnail path (changes when thumbnail is regenerated).
        # MD5 is a cache key here, never a security control — which is exactly why
        # usedforsecurity=False is required and not merely tidy: without it this call
        # RAISES on a host whose OpenSSL enforces FIPS, and every thumbnail fetch 500s.
        # Declaring it to the runtime also satisfies the linters, so the suppression
        # comments this line used to carry are gone.
        etag = hashlib.md5(thumbnail_path.encode(), usedforsecurity=False).hexdigest()

        return StreamingResponse(
            content=thumbnail_io,
            media_type=media_type,
            headers={
                "Content-Disposition": attachment_header(f"thumbnail.{ext}", disposition="inline"),
                "Cache-Control": cache_control,
                "ETag": f'"{etag}"',
                "Content-Length": str(content_length),
                "Vary": "Accept",  # CDN compatibility for content negotiation
                # Security headers (OWASP recommendations)
                "X-Content-Type-Options": "nosniff",  # Prevent MIME type sniffing
            },
        )
    except FileNotFoundError as e:
        # Thumbnail referenced in the DB but missing from storage
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Thumbnail not found in storage",
        ) from e
    except (HTTPException, DomainError):
        # Re-raise deliberate HTTP responses unchanged. The broad handler below turns
        # anything it catches into a 500, which would report a deliberate 401/403/404/422
        # raised inside this block as an internal server error (issue #431).
        raise
    except Exception as e:
        # The storage path / S3 error detail is logged, never returned (#859).
        logger.exception("Error retrieving thumbnail")
        raise ErrorHandler.internal_error("Could not retrieve the thumbnail.") from e
