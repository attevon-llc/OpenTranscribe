"""The contract a protected-media provider implements.

A leaf module: it imports nothing from the registry or the plugins, so a plugin can import it
without triggering the registry's plugin discovery.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from typing import Protocol

from app.schemas.protected_media import ProtectedMediaAuthConfig
from app.services.media_sources.protected_media_types import DownloadedMedia
from app.services.media_sources.protected_media_types import MediaRequest


class ProtectedMediaProvider(Protocol):
    """A media site that requires authentication to read or download."""

    def can_handle(self, request: MediaRequest) -> bool:
        """Return True when this provider is responsible for the request's URL."""
        ...

    def extract_info(self, request: MediaRequest) -> dict[str, Any]:
        """Look up metadata without downloading.

        A login on the request may be partial; a missing half falls back to the stored source
        configuration of ``request.user_id``.

        Returns:
            A yt-dlp-like dictionary that always has ``id``, ``title`` and ``extractor``.
        """
        ...

    def download(
        self,
        request: MediaRequest,
        directory: str,
        progress_callback: Callable[[int, str], None] | None = None,
    ) -> DownloadedMedia:
        """Download the media into ``directory``."""
        ...

    def get_public_auth_config(self, user_id: int | None = None) -> ProtectedMediaAuthConfig | None:
        """Describe the login form for this provider without exposing any secret.

        Returns:
            The form, or None when the provider has nothing to offer the user.
        """
        ...
