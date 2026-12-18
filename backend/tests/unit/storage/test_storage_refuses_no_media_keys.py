"""The storage seam refuses an imported transcript's ``no-media/`` sentinel (plan 12.6, D14).

``storage_path`` of an imported file is NOT NULL and names no object. Every reader goes through
``minio_service`` / ``MinIOService``; each refuses the sentinel before it touches the client, so a
route that forgot to look at ``source_kind`` answers 404 instead of presigning a URL to nothing.
The fake client fails the test if any call reaches it.
"""

from __future__ import annotations

import pytest

import app.services.storage.client as client_minio_service
import app.services.storage.objects as objects_minio_service
import app.services.storage.presigned as presigned_minio_service
from app.core.exceptions import ResourceNotFoundError
from app.core.media_origin import NO_MEDIA_PREFIX
from app.core.media_origin import is_no_media_key
from app.services.storage import minio_bucket_admin
from app.services.storage import storage_presign_identity

pytestmark = pytest.mark.unit

SENTINEL = f"{NO_MEDIA_PREFIX}user_7/file_42.imported"


class _TripwireClient:
    """Any attribute access means the seam let the sentinel through."""

    def __getattr__(self, name):
        raise AssertionError(f"the storage client was reached ({name}) for a no-media key")


@pytest.fixture(autouse=True)
def tripwire(monkeypatch):
    client = _TripwireClient()
    monkeypatch.setattr(client_minio_service, "minio_client", client)
    monkeypatch.setattr(storage_presign_identity, "presign_client", lambda: client)
    return client


def test_the_sentinel_is_under_the_refused_prefix_and_a_real_key_is_not():
    assert is_no_media_key(SENTINEL)
    assert not is_no_media_key("user_7/file_42/talk.mp3")
    assert not is_no_media_key("")
    assert not is_no_media_key(None)
    # the prefix is a path component, not a substring
    assert not is_no_media_key("user_7/no-media/talk.mp3")


@pytest.mark.parametrize(
    "call",
    [
        lambda: objects_minio_service.download_file(SENTINEL),
        lambda: presigned_minio_service.get_file_url(SENTINEL),
        lambda: presigned_minio_service.get_presigned_download_url(SENTINEL),
        lambda: presigned_minio_service.get_internal_presigned_url(SENTINEL),
        lambda: objects_minio_service.open_object_stream(SENTINEL),
        lambda: objects_minio_service.range_read(SENTINEL, 0, 16),
        lambda: minio_bucket_admin.MinIOService().download_file(SENTINEL, "never-written.bin"),
        lambda: minio_bucket_admin.MinIOService().get_presigned_url("media", SENTINEL),
        lambda: minio_bucket_admin.MinIOService().get_object("media", SENTINEL),
    ],
    ids=[
        "download_file",
        "get_file_url",
        "get_presigned_download_url",
        "get_internal_presigned_url",
        "open_object_stream",
        "range_read",
        "MinIOService.download_file",
        "MinIOService.get_presigned_url",
        "MinIOService.get_object",
    ],
)
def test_every_reader_refuses_the_sentinel_before_reaching_storage(call):
    with pytest.raises(ResourceNotFoundError) as caught:
        call()
    assert caught.value.status_code == 404
    assert "imported transcript" in str(caught.value.detail)


def test_a_real_key_still_reaches_the_client(monkeypatch):
    """Control: the refusal is about the prefix, not about every key."""
    with pytest.raises(AssertionError, match="storage client was reached"):
        objects_minio_service.download_file("user_7/file_42/talk.mp3")
