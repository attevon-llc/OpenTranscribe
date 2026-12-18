"""Abstract client interface + factory for watch sources.

Each source type (local folder, S3-compatible bucket, SMB/CIFS share) implements
``BaseWatchSourceClient``. The Celery scan/import tasks and the processing
pipeline talk to this interface only, so adding a source type is purely additive.
``create_client()`` decrypts stored credentials and returns the right client.
"""

from __future__ import annotations

import ipaddress
import logging
from abc import ABC
from abc import abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.models.watch_source import WatchSource
    from app.utils.url_validation import PinnedTarget

logger = logging.getLogger(__name__)


@dataclass
class RemoteFileInfo:
    """A file discovered in a watch source.

    ``path`` is the source-relative path used as the dedup key and passed back
    to ``download_file``. For local sources it is the absolute on-disk path.
    """

    path: str
    name: str
    size: int
    modified_time: datetime | None = None


class BaseWatchSourceClient(ABC):
    """Common interface every watch-source backend implements."""

    @abstractmethod
    def test_connection(self) -> tuple[bool, str]:
        """Return ``(ok, message)`` for the configured connection."""

    @abstractmethod
    def list_files(
        self,
        extensions: list[str] | None = None,
        recursive: bool = True,
        min_modified: datetime | None = None,
    ) -> list[RemoteFileInfo]:
        """List candidate media files, filtered by extension / age."""

    @abstractmethod
    def download_file(self, remote_path: str, local_path: str, max_bytes: int | None = None) -> int:
        """Copy ``remote_path`` to ``local_path``; return bytes written.

        Local sources may return the in-place size without copying. ``max_bytes`` is the
        tenant's byte ceiling: a source that states or delivers more raises
        :class:`app.utils.bounded_transfer.TransferLimitError` before or while the bytes move.
        """

    @abstractmethod
    def upload_file(self, local_path: str, remote_path: str) -> bool:
        """Write a local file back to the source (stitched output)."""

    def close(self) -> None:  # noqa: B027 - optional override
        """Release any held connection/session. Default: no-op."""

    def __enter__(self) -> BaseWatchSourceClient:
        """Enter the context; the client is closed on exit."""
        return self

    def __exit__(self, *exc: object) -> None:
        """Close the client."""
        self.close()


def resolve_watch_target(host_or_url: str | None, *, source_type: str) -> PinnedTarget | None:
    """Validate a watch source's server-side target and return the address that was checked.

    Any user can create a watch source, and its ``s3_endpoint_url`` / SMB ``server`` is
    fetched server-side — the same SSRF class as the LLM/ASR test-connection endpoints,
    and semi-blind because the connection error surfaces in the scan status.

    ``WATCH_ALLOW_PRIVATE_ENDPOINTS`` re-enables private targets, which is the norm for a
    self-hosted NAS on the LAN; it must stay off on a multi-tenant deployment. The flag only
    widens the address range: cloud instance-metadata hosts are refused in both modes, the
    same carve-out ``url_validation`` applies under ``allow_private=True``. The target is
    resolved in both modes too, so a host that does not resolve is refused.

    The result carries the validated IP so the caller can connect to THAT address: validating
    a hostname and then letting boto3 or smbprotocol resolve it again is a DNS-rebinding
    window (the same reason ``resolve_pinned_target`` exists for the OIDC and LLM paths).

    Returns:
        The pinned target, or ``None`` when there is no target to check (a local source).

    Raises:
        ValueError: if the target must not be contacted.
    """
    if not host_or_url:
        return None

    from app.core.config import settings
    from app.utils.url_validation import resolve_pinned_target

    allow_private = settings.WATCH_ALLOW_PRIVATE_ENDPOINTS
    target, reason = resolve_pinned_target(
        _watch_target_url(host_or_url), allow_private=allow_private
    )
    if target is None:
        logger.warning("Blocked %s watch source target %r: %s", source_type, host_or_url, reason)
        if allow_private:
            raise ValueError("The configured server address could not be used.")
        raise ValueError(
            "The configured server address could not be used. It must be a publicly "
            "reachable address, or set WATCH_ALLOW_PRIVATE_ENDPOINTS=true for a "
            "private/LAN source."
        )
    return target


def _assert_safe_watch_target(host_or_url: str | None, *, source_type: str) -> None:
    """Refuse a watch source pointing at internal infrastructure (issue #284 A0.10).

    Validated at the single construction point (``create_client``), so every caller is
    covered. See :func:`resolve_watch_target` for the rules.

    Raises:
        ValueError: if the target must not be contacted.
    """
    resolve_watch_target(host_or_url, source_type=source_type)


def _watch_target_url(host_or_url: str) -> str:
    """Wrap an SMB bare host as a URL so the same resolver and range checks apply.

    A bare IPv6 literal is bracketed first; unbracketed, ``urlparse`` reads its first
    group as the host and the rest as a port.
    """
    if "://" in host_or_url:
        return host_or_url
    try:
        is_v6 = ipaddress.ip_address(host_or_url).version == 6
    except ValueError:
        is_v6 = False
    return f"http://[{host_or_url}]" if is_v6 else f"http://{host_or_url}"


def _smb_connect_host(target: PinnedTarget | None) -> str | None:
    """The validated IPv4 address to dial for an SMB server named by hostname, else ``None``.

    smbprotocol resolves the server name itself when it connects, so the name is replaced by
    the address ``resolve_watch_target`` checked. An IP literal needs nothing, and an IPv6
    address cannot be spelled in a UNC path, so those keep the name (validated above).
    """
    if target is None or not target.pinned or ":" in target.address:
        return None
    return target.address


def create_client(source: WatchSource) -> BaseWatchSourceClient:
    """Build the right client for ``source.source_type`` with decrypted creds.

    Raises:
        ValueError: unknown source type.
        RuntimeError: optional dependency for the source type is not installed.
    """
    from app.utils.encryption import decrypt_api_key

    source_type = source.source_type
    if source_type == "local":
        from app.services.watch_sources.local_client import LocalWatchClient

        return LocalWatchClient(source)

    if source_type == "s3":
        from app.services.watch_sources.s3_client import S3WatchClient

        secret = (
            decrypt_api_key(source.encrypted_s3_secret_key)
            if source.encrypted_s3_secret_key
            else None
        )
        _assert_safe_watch_target(source.s3_endpoint_url, source_type="s3")
        return S3WatchClient(
            endpoint_url=source.s3_endpoint_url,
            bucket=source.s3_bucket_name,
            prefix=source.s3_prefix or "",
            region=source.s3_region,
            access_key_id=source.s3_access_key_id,
            secret_key=secret,
            use_ssl=source.s3_use_ssl,
        )

    if source_type == "smb":
        from app.services.watch_sources.smb_client import SMBWatchClient

        password = (
            decrypt_api_key(source.encrypted_smb_password)
            if source.encrypted_smb_password
            else None
        )
        smb_target = resolve_watch_target(source.smb_server, source_type="smb")
        return SMBWatchClient(
            server=source.smb_server,
            connect_host=_smb_connect_host(smb_target),
            share=source.smb_share,
            path=source.smb_path or "/",
            username=source.smb_username,
            password=password,
            domain=source.smb_domain,
            port=source.smb_port or 445,
        )

    raise ValueError(f"Unknown watch source type: {source_type!r}")


def parse_extensions(csv: str | None) -> list[str] | None:
    """Parse a CSV of file extensions into a normalized lowercase list.

    ``".MP4, mp3"`` → ``[".mp4", ".mp3"]``. Returns None when empty (= all).
    """
    if not csv or not csv.strip():
        return None
    out: list[str] = []
    for raw in csv.split(","):
        ext = raw.strip().lower()
        if not ext:
            continue
        if not ext.startswith("."):
            ext = "." + ext
        out.append(ext)
    return out or None
