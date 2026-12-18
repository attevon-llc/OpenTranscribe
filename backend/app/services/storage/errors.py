"""The storage error taxonomy: what a storage call raises, and the typed error it maps to."""

from __future__ import annotations

import urllib3
from minio.error import MinioException
from minio.error import S3Error

from app.core.exceptions import ResourceNotFoundError
from app.core.exceptions import StorageError
from app.core.exceptions import StorageUnavailableError
from app.core.media_origin import is_no_media_key

#: What a storage client call raises over the wire (no local-filesystem ``OSError``); use this
#: when the try body also touches local files, so a full disk is not reported as a storage outage.
#: What a storage call raises when the store could not answer: an S3 error response
#: (``MinioException``), a connection that never got one (urllib3's ``HTTPError``), or a
#: socket/DNS failure (``OSError``).
STORAGE_CLIENT_ERRORS = (MinioException, urllib3.exceptions.HTTPError)
STORAGE_UNAVAILABLE_ERRORS = (*STORAGE_CLIENT_ERRORS, OSError)


def storage_failure(action: str, exc: BaseException) -> StorageError:
    """Map a client exception to the typed storage error (the caller raises it ``from exc``).

    minio-py's ``S3Error`` is an error response from the store; ``ServerError`` is a 5xx;
    urllib3's ``HTTPError`` (retries exhausted, timeouts) and ``OSError`` (socket, DNS) mean
    no answer. All but ``S3Error`` are outages. The message carries the action and the S3
    error code only: no object name, endpoint or credentials.
    """
    if isinstance(exc, S3Error):
        return StorageError(f"Storage error while {action}: {exc.code}")
    return StorageUnavailableError(f"Storage unavailable while {action}: {type(exc).__name__}")


def refuse_no_media_key(object_name: str) -> None:
    """Refuse a key that names no object: an imported transcript's ``no-media/`` sentinel.

    The ONE check at the seam every reader goes through (download, presign, stream, range read),
    so a route that forgot to look at ``media_file.source_kind`` fails closed with a 404 instead
    of presigning a URL to nothing (plan section 12.6, D14). Writers are not governed: nothing
    writes under the prefix.

    Raises:
        ResourceNotFoundError: ``object_name`` is a media-less sentinel (404, never retried).
    """
    if is_no_media_key(object_name):
        raise ResourceNotFoundError("This file has no media: it is an imported transcript.")
