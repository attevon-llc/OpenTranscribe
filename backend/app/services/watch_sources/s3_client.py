"""S3-compatible watch-source client (boto3).

Works against AWS S3, MinIO, Backblaze B2, Wasabi, etc. via an explicit
``endpoint_url``. Lists objects under a prefix (paginated, handles >1000),
copies them to a local temp path for import, and can write stitched output back.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from pathlib import PurePosixPath
from typing import Any

from botocore.exceptions import BotoCoreError
from botocore.exceptions import ClientError

from app.services.watch_sources.base import BaseWatchSourceClient
from app.services.watch_sources.base import RemoteFileInfo
from app.services.watch_sources.base import resolve_watch_target
from app.utils.bounded_transfer import TransferBudget
from app.utils.exception_log_safety import MessageFreeTracebackFilter

logger = logging.getLogger(__name__)
# Endpoints and UNC paths can sit in exception text: frames only.
logger.addFilter(MessageFreeTracebackFilter())

_CONNECT_TIMEOUT = 10
_READ_TIMEOUT = 30


class S3WatchClient(BaseWatchSourceClient):
    """Watch an S3-compatible bucket/prefix."""

    def __init__(
        self,
        *,
        endpoint_url: str | None,
        bucket: str | None,
        prefix: str = "",
        region: str | None = None,
        access_key_id: str | None = None,
        secret_key: str | None = None,
        use_ssl: bool = True,
    ) -> None:
        """Connect to ``bucket`` at ``endpoint_url``; ``prefix`` scopes the listing."""
        if not bucket:
            raise ValueError("S3 source requires a bucket name")
        self._endpoint_url = endpoint_url or None
        self._bucket = bucket
        self._prefix = (prefix or "").lstrip("/")
        self._region = region or None
        self._access_key_id = access_key_id or None
        self._secret_key = secret_key or None
        self._use_ssl = use_ssl
        self._cached_client = None

    def _client(self) -> Any:
        if self._cached_client is None:
            import boto3
            from botocore.config import Config

            client = boto3.client(
                "s3",
                endpoint_url=self._endpoint_url,
                aws_access_key_id=self._access_key_id,
                aws_secret_access_key=self._secret_key,
                region_name=self._region,
                use_ssl=self._use_ssl,
                config=Config(
                    connect_timeout=_CONNECT_TIMEOUT,
                    read_timeout=_READ_TIMEOUT,
                    retries={"max_attempts": 3, "mode": "standard"},
                ),
            )
            if self._endpoint_url:
                client.meta.events.register("before-send.s3", self._pin_request)
            self._cached_client = client
        return self._cached_client

    @staticmethod
    def _pin_request(request: Any, **_kwargs: Any) -> None:
        """Send each request to the address the SSRF guard validated, not a fresh lookup.

        ``create_client`` validated the endpoint host, but botocore resolves it again when it
        connects, so a hostname that answers a public address to the check and
        ``169.254.169.254`` to the connection would reach the metadata service (DNS
        rebinding). botocore has no resolver hook, so the ``before-send`` event (botocore
        docs, "Events": it fires after signing) re-validates the host and, for a plain-HTTP
        endpoint, rewrites the URL to the validated IP and keeps the signed ``Host`` header,
        which is what ``resolve_pinned_target`` does for the OIDC and LLM paths.

        An HTTPS endpoint is re-validated but not rewritten: botocore verifies the certificate
        against the URL host, so an IP URL would fail TLS. That leaves a lookup between the
        check and the connect, but cloud metadata services speak plain HTTP, so a TLS
        handshake against one cannot succeed and nothing can be read from it.
        """
        target = resolve_watch_target(request.url, source_type="s3")
        if target is None or not target.pinned or target.scheme != "http":
            return
        request.url = target.url
        request.headers["Host"] = target.host_header

    def test_connection(self) -> tuple[bool, str]:
        """Check the bucket is reachable and say why not."""
        try:
            self._client().head_bucket(Bucket=self._bucket)
            return True, f"OK — bucket '{self._bucket}' reachable"
        except (BotoCoreError, ClientError, ValueError, OSError) as e:
            # Returned directly as the response body of
            # POST /watch-sources/{uuid}/test -- the OUTER handler in
            # api/endpoints/watch_sources.py only sanitizes an exception that
            # escapes this method, not this already-caught one (#859's
            # residual half, #914). A boto3 ClientError can quote the
            # endpoint_url/region; only the class of failure is returned.
            logger.warning("S3 watch source connection test failed", exc_info=True)
            return False, f"S3 connection failed ({type(e).__name__})"

    def list_files(
        self,
        extensions: list[str] | None = None,
        recursive: bool = True,
        min_modified: datetime | None = None,
    ) -> list[RemoteFileInfo]:
        """List objects under the prefix, filtered by extension and modification time."""
        client = self._client()
        paginator = client.get_paginator("list_objects_v2")
        results: list[RemoteFileInfo] = []

        # When not recursive, restrict to the immediate prefix level via Delimiter.
        kwargs = {"Bucket": self._bucket, "Prefix": self._prefix}
        if not recursive:
            kwargs["Delimiter"] = "/"

        for page in paginator.paginate(**kwargs):
            for obj in page.get("Contents", []):
                key = obj["Key"]
                if key.endswith("/"):  # pseudo-directory marker
                    continue
                name = PurePosixPath(key).name
                if extensions and PurePosixPath(name).suffix.lower() not in extensions:
                    continue
                modified = obj.get("LastModified")
                if min_modified and modified and modified < min_modified:
                    continue
                results.append(
                    RemoteFileInfo(
                        path=key,
                        name=name,
                        size=int(obj.get("Size", 0)),
                        modified_time=modified,
                    )
                )
        return results

    def download_file(self, remote_path: str, local_path: str, max_bytes: int | None = None) -> int:
        """Download to ``local_path``, refusing more than ``max_bytes``; returns the size."""
        client = self._client()
        # Resume: skip download if a correctly-sized temp already exists.
        expected = None
        try:
            head = client.head_object(Bucket=self._bucket, Key=remote_path)
            expected = int(head.get("ContentLength", 0))
        except (BotoCoreError, ClientError, ValueError):
            logger.debug("head_object failed for %s", remote_path, exc_info=True)
        # boto3's download_file is not a byte stream we can count, so the bound is the size S3
        # states before the transfer and the size on disk after it.
        budget = TransferBudget(max_bytes)
        budget.check_declared(expected)
        if expected and Path(local_path).exists() and Path(local_path).stat().st_size == expected:
            return expected
        client.download_file(self._bucket, remote_path, local_path)
        size = Path(local_path).stat().st_size
        budget.check_declared(size)
        if expected and size != expected:
            raise RuntimeError(f"S3 download size mismatch ({size} != {expected})")
        return size

    def upload_file(self, local_path: str, remote_path: str) -> bool:
        """Upload ``local_path`` as ``remote_path``; True on success."""
        self._client().upload_file(local_path, self._bucket, remote_path.lstrip("/"))
        return True

    def close(self) -> None:
        """Release the client."""
        self._cached_client = None
