"""The contract a protected-media provider implements.

A leaf module: it imports nothing from the registry or the plugins, so a plugin can import it
without triggering the registry's plugin discovery.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from typing import Protocol

from app.schemas.protected_media import ProtectedMediaAuthConfig
from app.services.protected_media_types import DownloadedMedia
from app.services.protected_media_types import MediaCredentials


class ProtectedMediaProvider(Protocol):
    """A media site that requires authentication to read or download."""

    def can_handle(self, url: str, user_id: int | None = None) -> bool:
        """Return True when this provider is responsible for ``url``."""
        ...

    def extract_info(
        self,
        url: str,
        credentials: MediaCredentials | None = None,
        user_id: int | None = None,
    ) -> dict[str, Any]:
        """Look up metadata without downloading.

        Args:
            url: The media URL.
            credentials: A login supplied with the request; a missing half falls back to the
                stored source configuration.
            user_id: The requesting user, for per-user sources.

        Returns:
            A yt-dlp-like dictionary that always has ``id``, ``title`` and ``extractor``.
        """
        ...

    def download(
        self,
        url: str,
        output_path: str,
        progress_callback: Callable[[int, str], None] | None = None,
        credentials: MediaCredentials | None = None,
        user_id: int | None = None,
    ) -> DownloadedMedia:
        """Download the media into the ``output_path`` directory."""
        ...

    def get_public_auth_config(self, user_id: int | None = None) -> ProtectedMediaAuthConfig | None:
        """Describe the login form for this provider without exposing any secret.

        Returns:
            The form, or None when the provider has nothing to offer the user.
        """
        ...
