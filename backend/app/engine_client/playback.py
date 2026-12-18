"""The engine's on-demand playback routes (``/v1/playback/*``, internal secret required).

The backend owns every viewer-facing decision (authorisation, tenancy, 404 concealment, audit);
the engine owns the transcode and its cache (the media playback design notes). This module is the one place the backend speaks the engine's playback HTTP contract:

* control calls (register a session, purge a file) are short, synchronous and bounded;
* the viewer path (playlist, init segment, media segment) is a streamed async request that the
  proxy forwards without buffering a segment whole.

Whether the engine serves playback at all is a Capacity feature (``playback.v1``), read through the
shared client's cached ``capacity()``; an engine without it, or an unreachable one, means
"unavailable", never a broken HLS URL.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Final

import httpx

import app.core.constants.playback as playback_constants
from app.engine_client import contract
from app.engine_client.client import EngineError
from app.engine_client.client import engine_registered
from app.engine_client.client import get_client
from app.engine_client.http_auth import EngineSecretError
from app.engine_client.http_auth import engine_auth_headers
from app.engine_client.location import engine_base_url

logger = logging.getLogger(__name__)

PLAYBACK_FEATURE: Final = contract.PLAYBACK_FEATURE

_CONTROL_TIMEOUT: Final = httpx.Timeout(10.0, connect=2.0)
#: ``code`` of the engine's refusal at ``playback.max_sessions``.
BUSY_CODE: Final = "playback_busy"


class PlaybackUnavailableError(Exception):
    """The engine cannot serve playback now: absent, too old, unreachable or answering errors."""


class PlaybackBusyError(Exception):
    """The engine is at ``playback.max_sessions``; the viewer retries (HTTP 503 ``playback_busy``)."""


@dataclass(frozen=True)
class SessionSpec:
    """What the engine needs to prepare one playback session (``PUT /v1/playback/sessions/{sid}``)."""

    file_uuid: str
    #: A fresh internal presigned URL of the original (the engine fetches it itself).
    source_url: str
    route: str
    audio_stream_index: int | None
    max_height: int
    #: ``cpu`` or ``auto`` (NVENC when the engine has a free hardware session).
    video_encoder: str = "cpu"

    def body(self) -> dict[str, object]:
        """The JSON body of the registration."""
        return {
            "file_uuid": self.file_uuid,
            "source_url": self.source_url,
            "route": self.route,
            "audio_stream_index": self.audio_stream_index,
            "max_height": self.max_height,
            "video_encoder": self.video_encoder,
        }


def _url(path: str) -> str:
    return f"{engine_base_url()}/v1/playback/{path.lstrip('/')}"


def _control_client() -> httpx.Client:
    """A short-lived client for the rare control calls (a session opens once per play)."""
    return httpx.Client(timeout=_CONTROL_TIMEOUT)


def _headers() -> dict[str, str]:
    try:
        return engine_auth_headers()
    except EngineSecretError as exc:
        raise PlaybackUnavailableError(str(exc)) from None


def playback_available() -> bool:
    """Whether this deployment's engine serves on-demand playback (feature ``playback.v1``)."""
    if not engine_registered():
        return False
    try:
        return PLAYBACK_FEATURE in get_client().capacity()
    except EngineError as exc:
        logger.warning("Cannot read the engine's capacity for playback (%s)", exc)
        return False


def _put(path: str, spec: SessionSpec) -> None:
    try:
        with _control_client() as client:
            response = client.put(_url(path), json=spec.body(), headers=_headers())
    except httpx.HTTPError as exc:
        raise PlaybackUnavailableError(
            f"engine playback unreachable: {type(exc).__name__}"
        ) from exc
    if response.status_code == httpx.codes.SERVICE_UNAVAILABLE and _is_busy(response):
        raise PlaybackBusyError
    if response.status_code not in (httpx.codes.OK, httpx.codes.ACCEPTED):
        raise PlaybackUnavailableError(
            f"engine refused a playback session ({response.status_code})"
        )


def register_session(session_id: str, spec: SessionSpec) -> None:
    """Register (or re-register: it is idempotent per ``session_id``) a playback session.

    Raises:
        PlaybackBusyError: The engine is at its session limit.
        PlaybackUnavailableError: The engine is unreachable or refused the request.
    """
    _put(f"sessions/{session_id}", spec)


def register_render(session_id: str, spec: SessionSpec) -> None:
    """Register (idempotently) a pre-render: the same body, the whole rendition written unthrottled.

    Raises:
        PlaybackBusyError: The engine is at its session limit.
        PlaybackUnavailableError: The engine is unreachable or refused the request.
    """
    _put(f"renders/{session_id}", spec)


@dataclass(frozen=True)
class RenderProgress:
    """``GET /v1/playback/renders/{sid}``: ``state`` is preparing, waiting, rendering, done or failed."""

    state: str
    done: int = 0
    total: int = 0


def render_progress(session_id: str) -> RenderProgress:
    """How far a pre-render is; asking is what drives the engine's job.

    Raises:
        PlaybackUnavailableError: The engine is unreachable, or forgot the render (it restarted).
    """
    try:
        with _control_client() as client:
            response = client.get(_url(f"renders/{session_id}"), headers=_headers())
    except httpx.HTTPError as exc:
        raise PlaybackUnavailableError(
            f"engine playback unreachable: {type(exc).__name__}"
        ) from exc
    if response.status_code != httpx.codes.OK:
        raise PlaybackUnavailableError(f"engine render status failed ({response.status_code})")
    body = response.json()
    return RenderProgress(
        state=str(body.get("state", "failed")),
        done=int(body.get("done", 0)),
        total=int(body.get("total", 0)),
    )


def read_rendered(session_id: str, path: str) -> bytes:
    """One finished render object (``main.m3u8``, ``init.mp4`` or ``seg/<n>.m4s``), whole.

    A segment is bounded by the engine's ``max_segment_bytes``, so reading one into memory is
    bounded too.

    Raises:
        PlaybackUnavailableError: The engine did not answer 200.
    """
    try:
        with _control_client() as client:
            response = client.get(_url(f"sessions/{session_id}/{path}"), headers=_headers())
    except httpx.HTTPError as exc:
        raise PlaybackUnavailableError(
            f"engine playback unreachable: {type(exc).__name__}"
        ) from exc
    if response.status_code != httpx.codes.OK:
        raise PlaybackUnavailableError(f"engine render object failed ({response.status_code})")
    return response.content


def close_session(session_id: str) -> None:
    """End a session's job (``DELETE /v1/playback/sessions/{sid}``); the engine's cache stays.

    Best effort: an unreachable engine already forgot it.
    """
    try:
        with _control_client() as client:
            client.delete(_url(f"sessions/{session_id}"), headers=_headers())
    except (httpx.HTTPError, PlaybackUnavailableError):
        logger.info("Could not close render session %s", session_id)


def purge_file(file_uuid: str) -> None:
    """Ask the engine to end every session of ``file_uuid`` and delete its cache (204 even if absent).

    Raises:
        PlaybackUnavailableError: The engine did not confirm; the caller retries.
    """
    try:
        with _control_client() as client:
            response = client.delete(_url(f"files/{file_uuid}"), headers=_headers())
    except httpx.HTTPError as exc:
        raise PlaybackUnavailableError(
            f"engine playback unreachable: {type(exc).__name__}"
        ) from exc
    if response.status_code not in (httpx.codes.OK, httpx.codes.NO_CONTENT, httpx.codes.NOT_FOUND):
        raise PlaybackUnavailableError(f"engine playback purge failed ({response.status_code})")


def _is_busy(response: httpx.Response) -> bool:
    try:
        return bool(response.json().get("code") == BUSY_CODE)
    except (ValueError, AttributeError):
        return False


_async_client: httpx.AsyncClient | None = None


def async_client() -> httpx.AsyncClient:
    """The proxy's shared client: bounded pool, short connect, a read bound above the engine's wait."""
    global _async_client
    if _async_client is None:
        _async_client = httpx.AsyncClient(
            timeout=httpx.Timeout(playback_constants.PLAYBACK_PROXY_READ_TIMEOUT_S, connect=2.0),
            limits=httpx.Limits(
                max_connections=playback_constants.PLAYBACK_PROXY_MAX_CONNECTIONS,
                max_keepalive_connections=playback_constants.PLAYBACK_PROXY_MAX_CONNECTIONS // 2,
            ),
        )
    return _async_client


async def close_async_client() -> None:
    """Close the shared client (application shutdown)."""
    global _async_client
    client, _async_client = _async_client, None
    if client is not None:
        await client.aclose()


async def open_stream(session_id: str, path: str, range_header: str | None) -> httpx.Response:
    """Start ``GET /v1/playback/sessions/{sid}/{path}`` and return the unread, streamed response.

    The caller must ``aclose()`` it (the proxy does so in a background task after the body is
    sent). ``Range`` is the only request header passed through.

    Raises:
        PlaybackUnavailableError: The engine is unreachable or timed out before answering.
    """
    request_headers = _headers()
    if range_header:
        request_headers["Range"] = range_header
    client = async_client()
    request = client.build_request(
        "GET", _url(f"sessions/{session_id}/{path}"), headers=request_headers
    )
    try:
        return await client.send(request, stream=True)
    except httpx.HTTPError as exc:
        raise PlaybackUnavailableError(
            f"engine playback unreachable: {type(exc).__name__}"
        ) from exc
