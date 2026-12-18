"""MediaCMS support for the protected-media registry.

A MediaCMS site is only ever contacted at an origin an operator or user configured as a media
source. Each import makes three requests (sign in, read the media record, download the file);
every one is validated and pinned to the checked address with ``pin_media_url``, sent through
its own ``pinned_requests_session`` and never allowed to redirect, so the user's token cannot be
steered to another host. Which sources apply to a user, and their stored credentials, come from
``MediaSourceResolver``.

Requests are made with ``requests``; the options used (``timeout``, ``verify``, ``stream``,
``allow_redirects``) are those documented in its Quickstart and Advanced Usage guides.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import ParseResult
from urllib.parse import parse_qs
from urllib.parse import quote
from urllib.parse import unquote
from urllib.parse import urljoin
from urllib.parse import urlparse

import requests

from app.core.exceptions import InvalidInputError
from app.core.exceptions import UpstreamServiceError
from app.schemas.protected_media import AuthField
from app.schemas.protected_media import ProtectedMediaAuthConfig
from app.services.media_sources.media_private_hosts import pin_media_url
from app.services.media_sources.media_source_resolution import MediaSourceResolver
from app.services.media_sources.protected_media_protocol import ProtectedMediaProvider
from app.services.media_sources.protected_media_types import DownloadedMedia
from app.services.media_sources.protected_media_types import MediaCredentials
from app.services.media_sources.protected_media_types import MediaRequest
from app.services.organizations.tenant_limits import effective_upload_ceiling
from app.utils.bounded_transfer import TransferBudget
from app.utils.bounded_transfer import iter_bounded
from app.utils.media_origin import UrlOrigin
from app.utils.media_origin import resolve_same_origin_url
from app.utils.media_origin import url_origin
from app.utils.url_validation import pinned_requests_session

logger = logging.getLogger(__name__)

_API_PREFIX = ["api", "v1", "media"]
_REQUEST_TIMEOUT = 30
_DOWNLOAD_TIMEOUT = 300
_CHUNK_SIZE = 1024 * 1024
_MAX_FILENAME_LENGTH = 200
_PROGRESS_START = 20
_PROGRESS_END = 60
_UNSAFE_FILENAME_CHARS = re.compile(r"[^\w\-. ]")

_UNKNOWN_HOST = "URL hostname is not in the configured media sources"
_NO_CREDENTIALS = (
    "Credentials for this media source are not configured. Either provide credentials in "
    "the request or configure them in Settings > Media Sources."
)


def _path_segments(parsed: ParseResult) -> list[str]:
    return [segment for segment in parsed.path.split("/") if segment]


def _media_token(parsed: ParseResult) -> str | None:
    """The decoded friendly token: the ``m`` query value, else the fourth ``/api/v1/media/<token>`` segment."""
    values = parse_qs(parsed.query).get("m")
    if values:
        return values[0]
    segments = _path_segments(parsed)
    if segments[:3] == _API_PREFIX and len(segments) > 3:
        return unquote(segments[3])
    return None


def _thumbnail_url(info: dict[str, Any], base_url: str) -> str | None:
    value = info.get("thumbnail_url")
    if not value:
        return None
    text = str(value)
    return text if urlparse(text).scheme else urljoin(base_url, text)


def _download_filename(info: dict[str, Any], token: str) -> str:
    stem = str(info.get("title") or info.get("name") or token)
    name = _UNSAFE_FILENAME_CHARS.sub("_", stem)[:_MAX_FILENAME_LENGTH]
    return name if "." in name else f"{name}.mp4"


class MediacmsProvider(MediaSourceResolver, ProtectedMediaProvider):
    """Reads and downloads media from a configured MediaCMS site."""

    def can_handle(self, request: MediaRequest) -> bool:
        """True for an http(s) URL on a configured source that points at a media item."""
        try:
            origin = url_origin(request.url)
            if origin is None or not self._is_allowed_host(origin, request.user_id):
                return False
            parsed = urlparse(request.url)
            if parse_qs(parsed.query).get("m"):
                return True
            return _path_segments(parsed)[:3] == _API_PREFIX
        # Fails to declining the URL; the yt-dlp fallback then fails visibly if nothing else handles it.
        except Exception:
            logger.debug("Could not decide whether MediaCMS handles the URL", exc_info=True)
            return False

    def _get_token_and_base_url(self, url: str, user_id: int | None = None) -> tuple[str, str]:
        """Return the friendly token and the configured origin the URL belongs to.

        Raises:
            InvalidInputError: If the host is not a configured source or no token is present.
        """
        origin = url_origin(url)
        base_url = self._configured_base_url(origin, user_id) if origin else None
        if base_url is None:
            raise InvalidInputError(_UNKNOWN_HOST)
        token = _media_token(urlparse(url))
        if not token:
            raise InvalidInputError("Missing media token (m query param or /api/v1/media/<token>)")
        return token, base_url

    def _resolve_credentials(
        self, origin: UrlOrigin | None, supplied: MediaCredentials | None, user_id: int | None
    ) -> MediaCredentials:
        """The login to use: request values first, each missing half filled from the stored source.

        Raises:
            InvalidInputError: If neither the request nor the stored source completes the login.
        """
        credentials = supplied or MediaCredentials()
        if not credentials.complete and origin is not None:
            stored_user, stored_password = self._get_stored_credentials(
                origin.netloc, user_id=user_id, scheme=origin.scheme
            )
            credentials = credentials.completed_from(
                MediaCredentials.of(stored_user, stored_password)
            )
        if not credentials.complete:
            raise InvalidInputError(_NO_CREDENTIALS)
        return credentials

    def _login_and_get_info(self, request: MediaRequest) -> tuple[str, str, dict[str, Any], str]:
        """Sign in to the MediaCMS site and read the media record.

        Returns:
            ``(friendly_token, base_url, media_info, auth_token)``.

        Raises:
            InvalidInputError: Missing credentials, unknown host, missing token, or a refused
                address.
            UpstreamServiceError: The site did not answer as expected.
        """
        user_id = request.user_id
        origin = url_origin(request.url)
        site_login = self._resolve_credentials(origin, request.credentials, user_id)
        if origin is None:
            raise InvalidInputError(_UNKNOWN_HOST)
        token, base_url = self._get_token_and_base_url(request.url, user_id=user_id)
        if base_url.startswith("http://"):
            logger.warning(
                "MediaCMS source %s is configured for plain http; credentials are sent unencrypted",
                urlparse(base_url).netloc,
            )
        verify = self._get_verify_ssl_for_host(origin.netloc, user_id=user_id, scheme=origin.scheme)

        try:
            # Defence in depth over the write-time guard on the stored hostname
            # (`media_private_hosts.assert_source_address_reachable`): rows configured before that guard existed are
            # still in the database, and a hostname that resolved publicly at write time
            # can resolve to 169.254.169.254 by the time it is fetched. `pin_media_url`
            # pins the checked address and `allow_redirects=False` refuses to follow a
            # redirect to anywhere else — see its docstring for both gaps this closes.
            login_target = pin_media_url(f"{base_url}/api/v1/login", purpose="MediaCMS login")
            with pinned_requests_session(login_target) as session:
                login = session.post(
                    login_target.url,
                    data={"username": site_login.username, "password": site_login.password},
                    headers=dict(login_target.headers),
                    timeout=_REQUEST_TIMEOUT,
                    verify=verify,
                    allow_redirects=False,
                )
                login.raise_for_status()
                auth_token = login.json().get("token")
            if not auth_token:
                raise UpstreamServiceError("MediaCMS login did not return an auth token")

            info_target = pin_media_url(
                f"{base_url}/api/v1/media/{quote(token, safe='')}", purpose="MediaCMS media info"
            )
            with pinned_requests_session(info_target) as session:
                info = session.get(
                    info_target.url,
                    headers={
                        "authorization": f"Token {auth_token}",
                        "accept": "application/json",
                        **info_target.headers,
                    },
                    timeout=_REQUEST_TIMEOUT,
                    verify=verify,
                    allow_redirects=False,
                )
                info.raise_for_status()
                media_info = info.json()
        except requests.exceptions.RequestException as exc:
            # The raw requests exception carries the FULL internal URL, including
            # host:port — never returned to the caller (#859).
            logger.error("MediaCMS media information request failed", exc_info=True)
            raise UpstreamServiceError(
                "Could not fetch media information from the configured media source."
            ) from exc
        return token, base_url, media_info, str(auth_token)

    def _build_media_info(
        self, friendly_token: str, base_url: str, info: dict[str, Any], url: str
    ) -> dict[str, Any]:
        """Map a MediaCMS media record onto the yt-dlp-like dictionary the pipeline expects."""
        return {
            "id": friendly_token,
            "title": info.get("title") or info.get("name") or friendly_token,
            "description": info.get("description"),
            "uploader": info.get("owner") or info.get("user"),
            "duration": info.get("duration"),
            "extractor": "mediacms",
            "thumbnail": _thumbnail_url(info, base_url),
            "original_media_url": info.get("original_media_url"),
            "source": "mediacms",
            "original_url": url,
            "mediacms_raw": info,
            "mediacms_base_url": base_url,
        }

    def extract_info(self, request: MediaRequest) -> dict[str, Any]:
        """Read the media record without downloading the file."""
        token, base_url, info, _auth_token = self._login_and_get_info(request)
        return self._build_media_info(token, base_url, info, request.url)

    def download(
        self,
        request: MediaRequest,
        directory: str,
        progress_callback: Callable[[int, str], None] | None = None,
    ) -> DownloadedMedia:
        """Download the original media file into ``directory``.

        Raises:
            UpstreamServiceError: The record has no usable download URL or the transfer failed.
        """
        token, base_url, media_info, auth_token = self._login_and_get_info(request)
        original_media_url = media_info.get("original_media_url")
        if not original_media_url:
            raise UpstreamServiceError("MediaCMS media info is missing 'original_media_url'")
        download_url = resolve_same_origin_url(base_url, str(original_media_url))
        if download_url is None:
            raise UpstreamServiceError("MediaCMS returned an invalid media URL")

        verify = self._verify_ssl_for(request.url, request.user_id)
        if progress_callback:
            progress_callback(_PROGRESS_START, "Starting authenticated media download...")

        filename = _download_filename(media_info, token)
        file_path = str(Path(directory) / filename)
        try:
            # Re-checked rather than trusted from the login leg: `download_url` is built
            # from a path the MediaCMS server chose, and the host is resolved again here.
            # Pinned + `allow_redirects=False` for the same reason as the login/info legs
            # above: a redirect on the download leg writes the redirected response BODY to
            # a file the user then owns, which is worse than the other two legs leaking it
            # back in a JSON field.
            target = pin_media_url(download_url, purpose="MediaCMS download")
            with (
                pinned_requests_session(target) as session,
                session.get(
                    target.url,
                    stream=True,
                    timeout=_DOWNLOAD_TIMEOUT,
                    verify=verify,
                    headers={"authorization": f"Token {auth_token}", **target.headers},
                    allow_redirects=False,
                ) as response,
            ):
                response.raise_for_status()
                total = int(response.headers.get("Content-Length") or 0)
                self._write_stream(
                    response,
                    file_path,
                    total,
                    progress_callback,
                    TransferBudget(effective_upload_ceiling(request.organization_id).max_bytes),
                )
        except requests.exceptions.RequestException as exc:
            # Clean up partial file on failure. The raw requests exception
            # carries the FULL internal URL, including host:port — never
            # returned to the caller (#859).
            if Path(file_path).exists():
                Path(file_path).unlink()
            logger.error("MediaCMS media download failed", exc_info=True)
            raise UpstreamServiceError(
                "Could not download the media file from the configured media source."
            ) from exc

        return DownloadedMedia(
            file_path=file_path,
            filename=filename,
            info=self._build_media_info(token, base_url, media_info, request.url),
        )

    def _verify_ssl_for(self, url: str, user_id: int | None) -> bool:
        """TLS verification for the source ``url`` is on; the global setting for an unknown origin."""
        origin = url_origin(url)
        if origin is None:
            return self.verify_ssl
        return self._get_verify_ssl_for_host(origin.netloc, user_id=user_id, scheme=origin.scheme)

    @staticmethod
    def _write_stream(
        response: requests.Response,
        file_path: str,
        total: int,
        progress_callback: Callable[[int, str], None] | None,
        budget: TransferBudget,
    ) -> None:
        """Stream the response body to ``file_path`` under ``budget``.

        Reports 20-60% when the size is known. A declared or delivered size over the
        budget raises :class:`TransferLimitError`, before the file is created for the former.
        """
        budget.check_declared(total)
        received = 0
        with Path(file_path).open("wb") as out:
            for chunk in iter_bounded(response.iter_content(chunk_size=_CHUNK_SIZE), budget):
                if not chunk:
                    continue
                out.write(chunk)
                received += len(chunk)
                if total > 0 and progress_callback:
                    percent = min(
                        int(_PROGRESS_START + 40 * received / total),
                        _PROGRESS_END,
                    )
                    progress_callback(percent, "Downloading media...")

    def get_public_auth_config(self, user_id: int | None = None) -> ProtectedMediaAuthConfig | None:
        """Describe the login form for the upload dialog; no credential is ever included."""
        hosts = sorted(self._get_allowed_hosts(user_id))
        if not hosts:
            return None
        return ProtectedMediaAuthConfig(
            hosts=hosts,
            hosts_with_stored_credentials=sorted(self._hosts_with_stored_credentials(user_id)),
            auth_type="user_password",
            fields=[
                AuthField(name="media_username", label="Media username", type="text"),
                AuthField(name="media_password", label="Media password", type="password"),
            ],
        )


provider = MediacmsProvider()
