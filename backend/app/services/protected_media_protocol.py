"""The contract a protected-media provider implements.

A leaf module: it imports nothing from the registry or the plugins, so a plugin can import it
without triggering the registry's plugin discovery.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from typing import Protocol


class ProtectedMediaProvider(Protocol):
    """A media site that requires authentication to read or download."""

    def can_handle(self, url: str, user_id: int | None = None) -> bool:
        """Return True when this provider is responsible for ``url``."""
        ...

    def extract_info(
        self,
        url: str,
        username: str | None = None,
        password: str | None = None,
        user_id: int | None = None,
    ) -> dict[str, Any]:
        """Look up metadata without downloading.

        Returns:
            A yt-dlp-like dictionary that always has ``id``, ``title`` and ``extractor``.
        """
        ...

    def download(
        self,
        url: str,
        output_path: str,
        progress_callback: Callable[[int, str], None] | None = None,
        username: str | None = None,
        password: str | None = None,
        user_id: int | None = None,
    ) -> dict[str, Any]:
        """Download the media into the ``output_path`` directory.

        Returns:
            ``{"file_path", "filename", "info"}``.
        """
        ...

    def get_public_auth_config(self, user_id: int | None = None) -> dict[str, Any]:
        """Describe the login form for this provider without exposing any secret.

        Returns:
            ``{"hosts": [...], "auth_type": str, "fields": [{"name", "label", "type"}, ...]}``,
            or an empty dictionary when the provider has nothing to offer the user.
        """
        ...
