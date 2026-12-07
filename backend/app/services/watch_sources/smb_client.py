"""SMB/CIFS watch-source client (smbprotocol).

Pure-Python SMB2/3 — no system ``mount`` / ``cifs-utils`` and runs as the
non-root container user. Walks the configured share path, copies files to a
local temp for import, and can write stitched output back.
"""

from __future__ import annotations

import logging
import os
from datetime import UTC
from datetime import datetime

from app.services.watch_sources.base import BaseWatchSourceClient
from app.services.watch_sources.base import RemoteFileInfo
from app.utils.bounded_transfer import TransferBudget
from app.utils.bounded_transfer import copy_bounded
from app.utils.exception_log_safety import MessageFreeTracebackFilter

logger = logging.getLogger(__name__)
# Endpoints and UNC paths can sit in exception text: frames only.
logger.addFilter(MessageFreeTracebackFilter())


def _smb_errors(*extra: type[Exception]) -> tuple[type[Exception], ...]:
    """What an SMB call raises. ``smbprotocol`` is absent from the lite image, so it is
    imported when an error is being classified, not at module import."""
    try:
        from smbprotocol.exceptions import SMBException
    except ImportError:
        return (OSError, *extra)
    return (SMBException, OSError, *extra)


_CHUNK = 64 * 1024


class SMBWatchClient(BaseWatchSourceClient):
    """Watch an SMB/CIFS share path."""

    def __init__(
        self,
        *,
        server: str | None,
        share: str | None,
        path: str = "/",
        username: str | None = None,
        password: str | None = None,
        domain: str | None = None,
        port: int = 445,
    ) -> None:
        if not server or not share:
            raise ValueError("SMB source requires server and share")
        self._server = server
        self._share = share.strip("/")
        self._path = (path or "/").strip("/")
        self._username = username
        self._password = password
        self._domain = domain
        self._port = port or 445
        self._registered = False

    @property
    def _base_unc(self) -> str:
        """UNC root for the configured share path."""
        unc = f"\\\\{self._server}\\{self._share}"
        if self._path:
            unc += "\\" + self._path.replace("/", "\\")
        return unc

    def _register(self) -> None:
        if self._registered:
            return
        import smbclient

        smbclient.register_session(
            self._server,
            username=self._username,
            password=self._password,
            port=self._port,
        )
        self._registered = True

    def test_connection(self) -> tuple[bool, str]:
        try:
            import smbclient

            self._register()
            # Listing the root path validates auth + path existence.
            smbclient.listdir(self._base_unc)
            return True, f"OK — \\\\{self._server}\\{self._share} reachable"
        except _smb_errors(ValueError, ImportError) as e:
            # Returned directly as the response body of
            # POST /watch-sources/{uuid}/test -- the OUTER handler in
            # api/endpoints/watch_sources.py only sanitizes an exception that
            # escapes this method, not this already-caught one (#859's
            # residual half, #914). smbprotocol can quote the server/share/UNC
            # path; only the class of failure is returned.
            logger.warning("SMB watch source connection test failed", exc_info=True)
            return False, f"SMB connection failed ({type(e).__name__})"

    def list_files(
        self,
        extensions: list[str] | None = None,
        recursive: bool = True,
        min_modified: datetime | None = None,
    ) -> list[RemoteFileInfo]:
        import smbclient

        self._register()
        results: list[RemoteFileInfo] = []
        base = self._base_unc

        walker = smbclient.walk(base) if recursive else [(base, [], smbclient.listdir(base))]
        for dirpath, _dirnames, filenames in walker:
            for fname in filenames:
                if extensions and os.path.splitext(fname)[1].lower() not in extensions:
                    continue
                full = dirpath.rstrip("\\") + "\\" + fname
                try:
                    st = smbclient.stat(full)
                except _smb_errors():
                    logger.debug("smb stat failed for %s", full, exc_info=True)
                    continue
                modified = datetime.fromtimestamp(st.st_mtime, tz=UTC)
                if min_modified and modified < min_modified:
                    continue
                results.append(
                    RemoteFileInfo(
                        path=full,
                        name=fname,
                        size=int(st.st_size),
                        modified_time=modified,
                    )
                )
        return results

    def download_file(self, remote_path: str, local_path: str, max_bytes: int | None = None) -> int:
        import smbclient

        self._register()
        budget = TransferBudget(max_bytes)
        with smbclient.open_file(remote_path, mode="rb") as src, open(local_path, "wb") as dst:
            written = copy_bounded(src, dst, budget, chunk_size=_CHUNK)
        # Size verify against the remote stat. The try covers ONLY the stat call —
        # a mismatch must propagate, not be swallowed by the skip handler that
        # exists for servers where stat() is unavailable (issue #293).
        try:
            expected = int(smbclient.stat(remote_path).st_size)
        except _smb_errors():
            logger.warning(
                "smb size verification skipped for %s (stat failed) — "
                "a truncated download cannot be detected for this file",
                remote_path,
                exc_info=True,
            )
        else:
            if written != expected:
                raise RuntimeError(f"SMB download size mismatch ({written} != {expected})")
        return written

    def upload_file(self, local_path: str, remote_path: str) -> bool:
        import smbclient

        self._register()
        with open(local_path, "rb") as src, smbclient.open_file(remote_path, mode="wb") as dst:
            while True:
                chunk = src.read(_CHUNK)
                if not chunk:
                    break
                dst.write(chunk)
        return True

    def close(self) -> None:
        if not self._registered:
            return
        try:
            import smbclient

            smbclient.delete_session(self._server, port=self._port)
        except _smb_errors():
            logger.debug("smb delete_session failed", exc_info=True)
        finally:
            self._registered = False
