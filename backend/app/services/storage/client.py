"""The storage clients: the shared media client, the bounded probe client and the takedown client.

``minio_client`` is rebound by tests (``patch``/``setattr`` on this module), so every other
storage module reads it as ``storage_client.minio_client``, never through its own import.
"""

from __future__ import annotations

import functools

import certifi
import urllib3
from minio import Minio

from app.core.constants.system import DEPENDENCY_PROBE_TIMEOUT_SECONDS
from app.core.env import env_str
from app.core.threadpool import api_threadpool_size
from app.services.storage import storage_backend

# Disable urllib3 warnings for self-signed certificates
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


# The storage client. STORAGE_BACKEND selects bundled MinIO (default, unchanged)
# or native AWS S3; both are minio-py clients so every call site below is shared.
# See app/services/storage/storage_backend.py for the backend differences.
def _ca_bundle_path() -> str:
    """CA bundle for storage TLS: ``SSL_CERT_FILE`` if set, else certifi's (minio-py's rule)."""
    return env_str("SSL_CERT_FILE") or certifi.where()


def shared_http_pool() -> urllib3.PoolManager:
    """Transport for the long-lived shared client: minio-py's default, with a bigger pool.

    Passing any ``http_client`` replaces minio-py's whole default (``Minio.__init__`` in
    ``minio/api.py``): ``maxsize=10``, 5-minute connect/read timeouts, ``CERT_REQUIRED``
    against ``SSL_CERT_FILE`` or certifi, ``Retry(total=5, backoff_factor=0.2,
    status_forcelist=[500, 502, 503, 504])``. Each is restated here and only ``maxsize``
    differs (#1378): with 10 connections per host, more than 10 concurrent threads discard
    connections after every request ("Connection pool is full") and re-handshake. It is
    derived from the API thread pool (:func:`app.core.threadpool.api_threadpool_size`), which
    is at least as large as any Celery pool here. ``block`` stays False (urllib3 default) so
    a burst above ``maxsize`` opens a throwaway connection instead of stalling a thread.

    Docs: urllib3 ``PoolManager`` (maxsize, block).
    """
    timeout = 5 * 60
    return urllib3.PoolManager(
        timeout=urllib3.Timeout(connect=timeout, read=timeout),
        maxsize=max(10, api_threadpool_size()),
        cert_reqs="CERT_REQUIRED",
        ca_certs=_ca_bundle_path(),
        retries=urllib3.Retry(total=5, backoff_factor=0.2, status_forcelist=[500, 502, 503, 504]),
    )


minio_client = storage_backend.build_storage_client(http_client=shared_http_pool())


@functools.lru_cache(maxsize=1)
def get_probe_client() -> Minio:
    """The storage client for health probes: same backend and credentials, bounded transport.

    One attempt, ``DEPENDENCY_PROBE_TIMEOUT_SECONDS`` to connect and to read — the
    shared client's 5-minute timeouts and 5 retries are what a probe must not inherit.
    TLS verification mirrors minio-py's own default pool (``SSL_CERT_FILE`` or certifi).
    """
    bound = DEPENDENCY_PROBE_TIMEOUT_SECONDS
    http_client = urllib3.PoolManager(
        timeout=urllib3.Timeout(connect=bound, read=bound),
        retries=urllib3.Retry(total=0),
        cert_reqs="CERT_REQUIRED",
        ca_certs=_ca_bundle_path(),
    )
    return storage_backend.build_storage_client(http_client=http_client)


@functools.lru_cache(maxsize=1)
def get_takedown_client() -> Minio:
    """The storage client for quarantine tags and cache-copy deletes: bounded, no retries.

    Same backend and credentials as :data:`minio_client`, with
    ``TAKEDOWN_STORAGE_TIMEOUT_SECONDS`` to connect and to read and no transport retries
    (the untag on release retries on its own, with a backoff).
    """
    from app.core.constants.takedown import TAKEDOWN_STORAGE_TIMEOUT_SECONDS

    bound = TAKEDOWN_STORAGE_TIMEOUT_SECONDS
    http_client = urllib3.PoolManager(
        timeout=urllib3.Timeout(connect=bound, read=bound),
        retries=urllib3.Retry(total=0),
        cert_reqs="CERT_REQUIRED",
        ca_certs=_ca_bundle_path(),
    )
    return storage_backend.build_storage_client(http_client=http_client)
