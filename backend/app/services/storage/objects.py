"""Object reads and writes in the media bucket: upload, download, delete, stream, range read."""

from __future__ import annotations

import io
import logging
from collections.abc import Iterator
from typing import TYPE_CHECKING
from typing import Any
from typing import BinaryIO

import urllib3
from minio.error import S3Error

from app.core.config import settings
from app.core.exceptions import StorageError
from app.services.storage import client as storage_client
from app.services.storage.errors import STORAGE_UNAVAILABLE_ERRORS
from app.services.storage.errors import refuse_no_media_key
from app.services.storage.errors import storage_failure

if TYPE_CHECKING:
    from app.services.storage.storage_versions import RemovalResult

logger = logging.getLogger(__name__)


def ensure_bucket_exists() -> None:
    """Ensure the media bucket exists, creating it if necessary."""
    try:
        if not storage_client.minio_client.bucket_exists(settings.MEDIA_BUCKET_NAME):
            storage_client.minio_client.make_bucket(settings.MEDIA_BUCKET_NAME)
    except STORAGE_UNAVAILABLE_ERRORS as e:
        raise storage_failure("ensuring the bucket exists", e) from e


def upload_file(file_content: BinaryIO, file_size: int, object_name: str, content_type: str) -> str:
    """Upload a file to MinIO.

    Args:
        file_content: File content as a BytesIO object
        file_size: Size of the file in bytes
        object_name: Object name in MinIO (path/filename)
        content_type: MIME type of the file

    Returns:
        Object name
    """
    ensure_bucket_exists()

    try:
        storage_client.minio_client.put_object(
            bucket_name=settings.MEDIA_BUCKET_NAME,
            object_name=object_name,
            data=file_content,
            length=file_size,
            content_type=content_type,
        )
        return object_name
    except STORAGE_UNAVAILABLE_ERRORS as e:
        raise storage_failure("uploading a file", e) from e


def download_file(object_name: str) -> tuple[io.BytesIO, int, str]:
    """Download a file from MinIO.

    Stays on the ROOT ``minio_client`` (issue #907): this is a server-side read (admin
    review, thumbnail proxy, pipeline consumers), not a browser-facing presign, so the
    quarantine Deny on the restricted identity must not apply here.

    Args:
        object_name: Object name in MinIO

    Returns:
        Tuple containing:
        - File content as BytesIO object
        - File size in bytes
        - Content type (MIME type)
    """
    refuse_no_media_key(object_name)
    logger = logging.getLogger(__name__)
    try:
        # Get the file from MinIO
        response = storage_client.minio_client.get_object(settings.MEDIA_BUCKET_NAME, object_name)

        # Get content type
        content_type = response.headers.get("content-type", "application/octet-stream")

        # Get content length
        content_length = int(response.headers.get("content-length", 0))

        # Read the entire file into memory
        file_content = response.read()

        # Close the response to free up resources
        response.close()
        response.release_conn()

        # Return tuple with file data as BytesIO, size, and content type
        return io.BytesIO(file_content), content_length, content_type
    except S3Error as e:
        if e.code == "NoSuchKey":
            # Missing object is a distinct, recoverable condition (callers map to 404)
            raise FileNotFoundError(f"Object not found in storage: {object_name}") from e
        logger.error(f"Error downloading file: {e}")
        raise storage_failure("downloading a file", e) from e
    except STORAGE_UNAVAILABLE_ERRORS as e:
        logger.error(f"Error downloading file: {e}")
        raise storage_failure("downloading a file", e) from e


def delete_file(object_name: str) -> RemovalResult:
    """Delete a media object completely: every version of it on a versioned bucket.

    Args:
        object_name: Object name in the media bucket.

    Returns:
        The removal count; its ``unverified`` is True when the bucket's versions could not
        be read, so whether old versions remain is unknown (an erasure records that partial).

    Raises:
        StorageError: Some version survived (a legal hold or retention, a refused call). The
            message is fixed text; ``__cause__`` is the ``StorageDeleteIncompleteError`` whose
            ``remaining`` names each surviving ``key@version``, and it is logged here.
            ``StorageUnavailableError`` when the store gave no answer.
    """
    from app.services.storage.storage_versions import StorageDeleteIncompleteError
    from app.services.storage.storage_versions import remove_completely

    try:
        return remove_completely(
            storage_client.minio_client, settings.MEDIA_BUCKET_NAME, names=[object_name]
        )
    except StorageDeleteIncompleteError as e:
        # The detail (object names, retention reason) stays on __cause__ and is logged here.
        logger.error("Delete left object versions behind: %s", e)
        raise StorageError("Error deleting file: some object versions remain") from e
    except STORAGE_UNAVAILABLE_ERRORS as e:
        raise storage_failure("deleting a file", e) from e


def delete_prefix(prefix: str) -> RemovalResult:
    """Delete every object under ``prefix`` (a directory-like key ending in ``/``), all versions.

    Same guarantees and errors as :func:`delete_file`.
    """
    from app.services.storage.storage_versions import StorageDeleteIncompleteError
    from app.services.storage.storage_versions import remove_completely

    try:
        return remove_completely(
            storage_client.minio_client, settings.MEDIA_BUCKET_NAME, prefix=prefix
        )
    except StorageDeleteIncompleteError as e:
        logger.error("Delete left object versions behind: %s", e)
        raise StorageError("Error deleting files: some object versions remain") from e
    except STORAGE_UNAVAILABLE_ERRORS as e:
        raise storage_failure("deleting files", e) from e


# 64 MiB is the sweet spot for a 10 GB file: ~160 parts, high throughput,
# predictable memory on the MinIO server. 5 MB (minio-py default) would
# require 2000 parts for the same file.
PRESIGNED_PUT_PART_SIZE = 64 * 1024 * 1024


def object_exists_and_size(object_name: str) -> int | None:
    """Return the object's size in bytes, or None if it is confirmed absent.

    Used by ``complete_upload`` to verify the browser actually delivered the
    bytes to MinIO before we dispatch the transcription pipeline. The caller
    treats ``None`` as proof the upload failed and deletes the ``media_file``
    row (B1) — so only a genuine "no such key" may return ``None``. Any other
    failure (MinIO restart, network hiccup) must propagate: swallowing it here
    previously made a transient storage outage indistinguishable from a
    missing object and deleted the user's already-uploaded file.
    """
    logger = logging.getLogger(__name__)
    try:
        stats = storage_client.minio_client.stat_object(settings.MEDIA_BUCKET_NAME, object_name)
        return int(stats.size) if stats.size is not None else None
    except S3Error as e:
        if e.code == "NoSuchKey":
            return None
        logger.error(f"Error checking object existence for {object_name}: {e}")
        raise


def open_object_stream(
    object_name: str, *, offset: int = 0, length: int = 0, chunk_bytes: int = 64 * 1024
) -> Iterator[bytes]:
    """Open a media-bucket object (or ``length`` bytes of it from ``offset``) for streaming.

    The GET is sent here, so a missing object or an outage raises before a response starts;
    the returned iterator reads the body in ``chunk_bytes`` pieces and releases the connection
    when it ends or is closed (urllib3 ``HTTPResponse.stream``). Stays on the ROOT client like
    :func:`download_file`: a server-side read the caller has already authorised.

    Raises:
        FileNotFoundError: The object does not exist.
        StorageError: The store answered with an error, or could not be reached.
    """
    refuse_no_media_key(object_name)
    try:
        response = storage_client.minio_client.get_object(
            settings.MEDIA_BUCKET_NAME, object_name, offset=offset, length=length
        )
    except S3Error as e:
        if e.code == "NoSuchKey":
            raise FileNotFoundError(f"Object not found in storage: {object_name}") from e
        raise storage_failure("reading an object", e) from e
    except STORAGE_UNAVAILABLE_ERRORS as e:
        raise storage_failure("reading an object", e) from e
    return _drain(response, chunk_bytes)


def _drain(response: Any, chunk_bytes: int) -> Iterator[bytes]:
    try:
        yield from response.stream(chunk_bytes)
    finally:
        response.close()
        response.release_conn()


def range_read(object_name: str, offset: int, length: int) -> bytes:
    """Read ``length`` bytes starting at ``offset`` from a MinIO object.

    Used by the imohash fingerprinter to sample first/middle/last chunks
    without downloading the full file.
    """
    refuse_no_media_key(object_name)
    _logger = logging.getLogger(__name__)
    response = None
    try:
        response = storage_client.minio_client.get_object(
            bucket_name=settings.MEDIA_BUCKET_NAME,
            object_name=object_name,
            offset=int(offset),
            length=int(length),
        )
        return bytes(response.read())
    finally:
        if response is not None:
            try:
                response.close()
                response.release_conn()
            except (OSError, urllib3.exceptions.HTTPError) as e:
                _logger.debug(f"range_read close failed for {object_name}: {e}", exc_info=True)


def upload_file_tuned(
    file_content: BinaryIO,
    file_size: int,
    object_name: str,
    content_type: str,
) -> str:
    """Upload a file to MinIO with tuned multipart part size.

    Identical behavior to ``upload_file`` but passes ``part_size`` for
    the minio-py multipart path so large uploads use ~64 MiB parts
    instead of the 5 MB default (12.8× fewer parts → ~2× throughput).
    """
    ensure_bucket_exists()
    storage_client.minio_client.put_object(
        bucket_name=settings.MEDIA_BUCKET_NAME,
        object_name=object_name,
        data=file_content,
        length=file_size,
        content_type=content_type,
        part_size=PRESIGNED_PUT_PART_SIZE if file_size >= PRESIGNED_PUT_PART_SIZE else 0,
    )
    return object_name
