"""Values that cross the protected-media boundary.

A leaf module, so the provider contract, the registry, the download service and the Celery task
can all import it without pulling in one another.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from typing import Any


@dataclass(frozen=True)
class MediaCredentials:
    """A site login supplied with one import request.

    Either half may be missing: a provider fills a missing half from the stored source
    configuration. ``password`` is left out of ``repr`` so a traceback or a log line that prints
    the object never carries the secret.
    """

    username: str | None = None
    password: str | None = field(default=None, repr=False)

    @classmethod
    def of(cls, username: str | None, password: str | None) -> MediaCredentials | None:
        """Build credentials from raw request values; None when both are empty."""
        if not (username or password):
            return None
        return cls(username=username or None, password=password or None)

    @classmethod
    def from_handoff(cls, stored: Mapping[str, str]) -> MediaCredentials | None:
        """Rebuild credentials from the payload the Celery task fetched from Redis."""
        return cls.of(stored.get("media_username"), stored.get("media_password"))

    def to_handoff(self) -> dict[str, str | None]:
        """The payload stashed in Redis for the download task.

        The key names are part of the queued-message contract and do not follow the Python
        attribute names.
        """
        return {"media_username": self.username, "media_password": self.password}

    @property
    def complete(self) -> bool:
        """True when both a username and a password are present."""
        return bool(self.username and self.password)

    def completed_from(self, fallback: MediaCredentials | None) -> MediaCredentials:
        """These credentials with each missing half taken from ``fallback``."""
        if fallback is None:
            return self
        return MediaCredentials(
            username=self.username or fallback.username,
            password=self.password or fallback.password,
        )


@dataclass(frozen=True)
class MediaRequest:
    """One fetch: the URL to read, on behalf of whom, and with which login.

    The provider contract and the download path pass this single value instead of repeating
    the same arguments at every hop. ``organization_id`` scopes the byte ceiling of the fetch.
    """

    url: str
    user_id: int | None = None
    credentials: MediaCredentials | None = None
    organization_id: int | None = None


@dataclass(frozen=True)
class DownloadedMedia:
    """A media file written to disk, with the metadata it was resolved from.

    ``info`` is the yt-dlp-shaped dictionary the shared metadata path reads (``id``, ``title``,
    ``extractor``, ...).
    """

    file_path: str
    filename: str
    info: dict[str, Any]
