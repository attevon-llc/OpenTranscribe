"""``object_presign``: a stored object's source URL without a MinIO round trip.

``engine_client.media.object_source`` names a stored recording by a presigned URL, which the real
client signs against a live endpoint (it looks the bucket's region up first). Tests of a request
the engine receives take this instead: the URL is deterministic and records what was asked for,
so a test reads the bucket, key and lifetime off ``object_presign.calls`` and the URL off
``request.source.presigned_url``. Autouse: any test that reaches an engine call naming a stored
object (embed, align, a job request) would otherwise sign against a MinIO that is not there.
A test marked ``integration`` talks to the live engine, which refuses a URL whose signature the
store never issued ("Unable to access the uploaded file"), so the fixture leaves those alone:
the test signs its own (``engine_store.engine_store_presign``).
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field

import pytest

from app.core.config import settings


@dataclass
class PresignCalls:
    """What ``get_internal_presigned_url`` was asked, in order: ``(bucket, key, expires)``."""

    calls: list[tuple[str, str, int]] = field(default_factory=list)

    @staticmethod
    def url(bucket: str, key: str) -> str:
        return f"http://minio:9000/{bucket}/{key}?X-Amz-Signature=test"


@pytest.fixture(autouse=True)
def object_presign(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> PresignCalls:
    recorded = PresignCalls()
    if request.node.get_closest_marker("integration"):
        return recorded

    def _presign(object_name: str, expires: int = 3600, *, bucket_name: str | None = None) -> str:
        bucket = bucket_name or settings.MEDIA_BUCKET_NAME
        recorded.calls.append((bucket, object_name, expires))
        return recorded.url(bucket, object_name)

    monkeypatch.setattr("app.engine_client.media.get_internal_presigned_url", _presign)
    return recorded
