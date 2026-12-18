"""Presigned URLs: browser-facing GETs (presign identity), server-to-server GETs and upload PUTs."""

from __future__ import annotations

import datetime
import logging

from minio.error import MinioException

from app.core.config import settings
from app.core.exceptions import StorageError
from app.services.storage import client as storage_client
from app.services.storage import objects as storage_objects
from app.services.storage import storage_presign_identity
from app.services.storage.errors import STORAGE_UNAVAILABLE_ERRORS
from app.services.storage.errors import refuse_no_media_key
from app.services.storage.errors import storage_failure
from app.services.storage.storage_backend import clamp_presigned_expiry
from app.services.storage.storage_backend import rewrite_public_host
from app.utils.content_disposition import attachment_header

logger = logging.getLogger(__name__)


def get_file_url(object_name: str, expires: int = 0, content_type: str | None = None) -> str:
    """Get a browser-reachable presigned URL for a file in object storage.

    Args:
        object_name: Object key.
        expires: URL lifetime in seconds. Clamped to ``PRESIGNED_URL_MAX_SECONDS``
            (6 h default); 0 or invalid means "use the ceiling". The old 24 h
            default could not survive an IAM-role STS session (issue #284 A1.12).
        content_type: If given, signed in as ``response-content-type`` so the
            response carries this type rather than the object's stored
            Content-Type. An object uploaded before issue #1044 can still carry
            the uploading browser's alias, e.g. ``audio/vnd.wave``.

    Returns:
        Presigned URL that directly accesses the media file
    """
    refuse_no_media_key(object_name)
    try:
        expires = clamp_presigned_expiry(expires)

        # Debug logging
        logger = logging.getLogger(__name__)
        logger.info(f"Getting presigned URL for {object_name} with expires={expires} seconds")

        # Browser-facing presign: signed by the restricted presign identity (issue #907)
        # so a takedown's quarantine tag can revoke this URL after it's already been
        # handed to a browser. Falls back to the root client if the identity is
        # unavailable — see storage_presign_identity.presign_client.
        client = storage_presign_identity.presign_client()
        response_headers: dict[str, str | list[str] | tuple[str]] | None = (
            {"response-content-type": content_type} if content_type else None
        )

        # Create a direct URL using the get_presigned_url method
        try:
            # Try using the presigned_get_object method with a timedelta
            delta = datetime.timedelta(seconds=expires)
            url = client.presigned_get_object(
                bucket_name=settings.MEDIA_BUCKET_NAME,
                object_name=object_name,
                expires=delta,
                response_headers=response_headers,
            )
        except (MinioException, TypeError, ValueError) as inner_e:
            logger.info(
                f"First attempt failed: {inner_e}, trying alternative method", exc_info=True
            )
            # If that fails, try using the raw method with timedelta
            url = client.get_presigned_url(
                "GET",
                settings.MEDIA_BUCKET_NAME,
                object_name,
                expires=datetime.timedelta(seconds=expires),
                response_headers=response_headers,
            )

        # Verify the URL is valid
        if not url or not url.startswith("http"):
            raise ValueError(f"Invalid URL generated: {url}")

        # Point the URL at the browser-facing endpoint. MinIO signs with its internal
        # hostname, so it must be rewritten (to MINIO_PUBLIC_URL/STORAGE_PUBLIC_URL, or
        # the /s3 proxy path by default); native S3 already signs a public host and is
        # returned untouched.
        url = rewrite_public_host(str(url))

        # Log the generated URL (truncated for security)
        logger.info(f"Generated presigned URL: {url[:50]}...")

        return url
    except STORAGE_UNAVAILABLE_ERRORS as e:
        logger.error(f"Error in get_file_url: {e}")
        raise storage_failure("presigning a URL", e) from e
    except ValueError as e:  # an unusable presigned URL, or an expiry the signer rejects
        logger.error(f"Error in get_file_url: {e}")
        raise StorageError("Storage could not produce a usable presigned URL") from e


def get_presigned_download_url(
    object_name: str,
    *,
    bucket_name: str | None = None,
    download_filename: str | None = None,
    content_type: str | None = None,
    expires: int = settings.MEDIA_URL_EXPIRE_SECONDS,
) -> str:
    """Generate a browser-reachable presigned GET URL that forces a download.

    Adds S3 ``response-content-disposition`` / ``response-content-type`` overrides
    so the browser saves the object under ``download_filename`` with the right MIME,
    regardless of the underlying object key. The internal MinIO host is rewritten to
    the browser-facing endpoint (``STORAGE_PUBLIC_URL``/``MINIO_PUBLIC_URL`` or the
    ``/s3`` proxy path) so the same URL works in dev (Vite proxy) and prod (nginx);
    a native-S3 URL is already public and is returned unchanged.

    Args:
        object_name: Object key.
        bucket_name: Bucket holding the object (defaults to the media bucket).
        download_filename: Filename the browser should save as (Content-Disposition).
        content_type: MIME type to report.
        expires: URL lifetime in seconds (clamped to ``PRESIGNED_URL_MAX_SECONDS``).

    Returns:
        A presigned, browser-reachable download URL.
    """
    refuse_no_media_key(object_name)
    bucket = bucket_name or settings.MEDIA_BUCKET_NAME
    response_headers: dict[str, str | list[str] | tuple[str]] = {}
    if download_filename:
        response_headers["response-content-disposition"] = attachment_header(download_filename)
    if content_type:
        response_headers["response-content-type"] = content_type

    # Browser-facing presign (issue #907) — see get_file_url's comment.
    url = storage_presign_identity.presign_client().presigned_get_object(
        bucket_name=bucket,
        object_name=object_name,
        expires=datetime.timedelta(seconds=clamp_presigned_expiry(expires)),
        response_headers=response_headers or None,
    )
    return rewrite_public_host(str(url))


def get_internal_presigned_url(
    object_name: str, expires: int = 3600, *, bucket_name: str | None = None
) -> str:
    """Get a presigned URL for server-to-server access (no hostname rewriting).

    Deliberately stays on the ROOT client, never the restricted presign identity: this is
    for server-to-server pipeline fetches that never reach a browser, and must not wedge
    on a takedown mid-job (issue #907). ``bucket_name`` defaults to the media bucket; the
    derived cache (a masked copy the engine reads) passes its own.
    """
    refuse_no_media_key(object_name)
    delta = datetime.timedelta(seconds=clamp_presigned_expiry(expires))
    return str(
        storage_client.minio_client.presigned_get_object(
            bucket_name=bucket_name or settings.MEDIA_BUCKET_NAME,
            object_name=object_name,
            expires=delta,
        )
    )


# ---------------------------------------------------------------------------
# Presigned PUT helpers (Phase 2 of the timing audit plan)
#
# The legacy upload path buffers the entire file in the API container's heap
# (up to 50 GB) before calling put_object. Presigned PUTs let the browser
# stream bytes directly to MinIO, removing the API's heap pressure and
# cutting HTTP-response latency from 19-40 s to ~100 ms for a 200 MB video.
# See docs-site/docs/developer-guide/performance-testing.md for the full flow description.
# ---------------------------------------------------------------------------


def presigned_put_url(
    object_name: str,
    expires: int = 4 * 3600,
    *,
    rewrite_host: bool = True,
) -> str:
    """Generate a presigned PUT URL for direct browser → object-storage upload.

    Args:
        object_name: Target object path in ``MEDIA_BUCKET_NAME``.
        expires: URL expiration in seconds. Defaults to 4 hours — enough for
            very large uploads on slow connections. Clamped to
            ``PRESIGNED_URL_MAX_SECONDS``.
        rewrite_host: If True (the default) the internal storage hostname is
            rewritten to the browser-facing URL via
            ``storage_backend.rewrite_public_host``. Set False for
            server-to-server callers that can reach storage directly.

    Returns:
        A signed URL the browser can PUT bytes to with no further auth.

    Note:
        The caller is responsible for checking ``storage_backend.supports_single_put``
        first: AWS S3 rejects a single PUT over 5 GiB, so an oversized object must
        take the API-mediated (multipart) upload path instead.

    Stays on the ROOT client (issue #907): this signs a PUT, and the presign identity's
    Deny condition only applies to GetObject — writes don't need, and must not have, the
    restricted identity.
    """
    storage_objects.ensure_bucket_exists()
    delta = datetime.timedelta(seconds=clamp_presigned_expiry(expires))
    url = str(
        storage_client.minio_client.presigned_put_object(
            bucket_name=settings.MEDIA_BUCKET_NAME,
            object_name=object_name,
            expires=delta,
        )
    )
    if rewrite_host:
        url = rewrite_public_host(url)
    return url
