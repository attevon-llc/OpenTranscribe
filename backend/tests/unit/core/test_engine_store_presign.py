"""``engine_store_presign``: a presigned URL the engine can fetch, signed from a host-network gate.

A gate phase runs on the host network, so the app's MinIO client signs for ``localhost:<port>``;
the engine's SSRF fence allows only the compose-network name (``minio:9000``), and answers a
URL for any other host with "Unable to access the uploaded file". The helper signs for the
engine's own view of the store, with no network round trip.
"""

from urllib.parse import urlsplit

from tests.fixtures.engine_store import ENGINE_STORE_ENDPOINT
from tests.fixtures.engine_store import engine_store_presign


def test_the_url_names_the_host_the_engine_is_allowed_to_fetch():
    url = engine_store_presign("tests/g3/a.wav", 300, bucket_name="media")

    parts = urlsplit(url)
    assert parts.netloc == ENGINE_STORE_ENDPOINT == "minio:9000"
    assert parts.path == "/media/tests/g3/a.wav"
    assert "X-Amz-Signature=" in parts.query and "X-Amz-Expires=300" in parts.query


def test_the_bucket_defaults_to_the_media_bucket():
    from app.core.config import settings

    url = engine_store_presign("k.wav")

    assert urlsplit(url).path == f"/{settings.MEDIA_BUCKET_NAME}/k.wav"
