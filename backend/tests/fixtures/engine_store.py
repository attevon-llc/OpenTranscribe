"""Presign a stored object for the engine from a process that is not on the compose network.

A gate phase runs on the host network (``scripts/lib/gate-engine-env.sh``), so the app's MinIO
client signs for ``localhost:<published port>``. The engine fetches a presigned URL only from
the hosts in its ``decode.allowed_hosts``, which the compose file sets to ``minio:9000``
(``docker-compose.yml``, ``OT_ENGINE__DECODE__ALLOWED_HOSTS``); a URL for any other host is
refused as "Unable to access the uploaded file". A test that hands the engine a stored object
signs with this instead. Signing is local (the region is given, so there is no lookup), and the
signature covers the host, so the URL cannot be a rewrite of the app's.
"""

from __future__ import annotations

import datetime

from minio import Minio

from app.core.config import settings

#: What the engine's allow-list names; the engine reaches the store as this.
ENGINE_STORE_ENDPOINT = "minio:9000"
#: The bundled MinIO's region (its default), given so signing makes no round trip.
_REGION = "us-east-1"


def engine_store_presign(
    object_name: str, expires: int = 3600, *, bucket_name: str | None = None
) -> str:
    """Same signature as ``minio_service.get_internal_presigned_url``, signed for the engine."""
    client = Minio(
        ENGINE_STORE_ENDPOINT,
        access_key=settings.MINIO_ROOT_USER,
        secret_key=settings.MINIO_ROOT_PASSWORD,
        secure=False,
        region=_REGION,
    )
    return client.presigned_get_object(
        bucket_name or settings.MEDIA_BUCKET_NAME,
        object_name,
        expires=datetime.timedelta(seconds=expires),
    )
