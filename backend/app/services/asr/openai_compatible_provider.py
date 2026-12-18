"""Bring-your-own OpenAI-compatible ASR provider (#883).

Talks to any server that implements ``POST {base_url}/audio/transcriptions`` (speaches /
faster-whisper-server, LiteLLM, vLLM, a LAN box) through the pinned ``openai`` SDK
(``client.audio.transcriptions.create``; docs: https://github.com/openai/openai-python and
https://platform.openai.com/docs/api-reference/audio/createTranscription).

Design choices, all deliberate:

- The base URL is user-supplied, so it goes through ``endpoint_guard`` (SSRF) at construction,
  before any client exists. Private ranges stay refused unless the operator sets
  ``ASR_ALLOW_PRIVATE_ENDPOINTS``.
- The SDK is given our own ``httpx2.Client`` with ``follow_redirects=False`` (the SDK default
  client follows redirects), so a vetted public host cannot bounce a request, with the audio
  attached, to a metadata or internal address.
- No client-side size cap (servers set their own limits); a long bounded read timeout and a
  clear error on HTTP 413 instead. ``max_retries=0``: retries belong to the Celery /
  ``ASRRateLimitedError`` path, not hidden in the SDK.
- The API key is optional (many self-hosted servers have none); the SDK refuses an empty key,
  so a placeholder is sent.
- Speakers come only from the response (``speaker`` on segments), never from the model name,
  so ``supports_diarization`` is False.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx2

from app.core.constants.asr import ASR_OPENAI_COMPATIBLE_READ_TIMEOUT_S
from app.core.exceptions import ASRConfigurationError
from app.utils.exception_log_safety import MessageFreeTracebackFilter

from ._openai_response import parse_openai_segments
from .base import ASRProvider
from .endpoint_guard import resolve_guarded_base_url
from .types import ASRConfig
from .types import ASRResult
from .types import ASRSegment

logger = logging.getLogger(__name__)
# Provider SDK errors can quote credentials in their message: log frames only.
logger.addFilter(MessageFreeTracebackFilter())

_PLACEHOLDER_KEY = "not-needed"
_LABEL = "OpenAI-compatible"
_PROVIDER = "openai_compatible"
_FORMAT_REJECTION_MARKERS = ("response_format", "timestamp_granularit", "verbose_json")


def _http_client(**extra: Any) -> httpx2.Client:
    """The SDK's own transport library (openai 3.x runs on ``httpx2``), redirects off.

    ``extra`` exists so tests can put a ``MockTransport`` under the real settings.
    """
    return httpx2.Client(
        follow_redirects=False,
        timeout=httpx2.Timeout(
            connect=10, read=ASR_OPENAI_COMPATIBLE_READ_TIMEOUT_S, write=300, pool=10
        ),
        **extra,
    )


def _host_of(url: str) -> str:
    return urlsplit(url).hostname or "the endpoint"


def _granularity(segments: list[ASRSegment]) -> str:
    if any(s.words for s in segments):
        return "word"
    if segments and all(s.end > s.start for s in segments):
        return "segment"
    return "none"


class OpenAICompatibleProvider(ASRProvider):
    """ASR provider for OpenAICompatible."""

    def __init__(self, api_key: str | None, model_name: str, base_url: str | None):
        """Initialize the OpenAICompatibleProvider."""
        if not (model_name or "").strip():
            raise ASRConfigurationError(f"A model name is required for {_LABEL}.")
        guarded = resolve_guarded_base_url(base_url or "", provider_label=_LABEL, default=None)
        parts = urlsplit(guarded)
        if parts.username or parts.password:
            raise ASRConfigurationError(
                f"The configured {_LABEL} base URL must not contain credentials; use the API "
                "key field."
            )
        # Users give the server root or the /v1 URL; the SDK appends /audio/transcriptions.
        self._base_url = guarded if parts.path.strip("/") else f"{guarded}/v1"
        self._api_key = api_key or ""
        self._model_name = model_name.strip()

    @property
    def provider_name(self) -> str:
        """Return the provider's identifier."""
        return _PROVIDER

    def supports_diarization(self) -> bool:
        """Return whether this provider can label speakers."""
        return False

    def supports_translation(self) -> bool:
        """Return whether this provider can translate to English."""
        return False

    def _client(self) -> Any:
        from openai import OpenAI

        return OpenAI(
            base_url=self._base_url,
            api_key=self._api_key or _PLACEHOLDER_KEY,
            max_retries=0,
            http_client=_http_client(),
        )

    def validate_connection(self) -> tuple[bool, str, float]:
        """List models; a server without ``/models`` (404/405) still counts as reachable."""
        import openai

        start = time.time()
        try:
            self._client().models.list()
            return True, f"{_LABEL} connection successful", (time.time() - start) * 1000
        except openai.APIStatusError as exc:
            ms = (time.time() - start) * 1000
            if exc.status_code in (404, 405):
                return True, "Endpoint reachable; /models is not implemented", ms
            logger.warning("%s connection test failed", _LABEL, exc_info=True)
            return False, self._failure_text(exc), ms
        except Exception as exc:  # provider-SDK boundary: the probe reports, never raises
            logger.warning("%s connection test failed", _LABEL, exc_info=True)
            return False, self._failure_text(exc), (time.time() - start) * 1000

    def _failure_text(self, exc: Exception) -> str:
        import openai

        host = _host_of(self._base_url)
        if isinstance(exc, openai.APITimeoutError):
            return f"Timed out waiting for {host}."
        if isinstance(exc, openai.APIConnectionError):
            return f"Could not connect to {host}."
        if isinstance(exc, openai.APIStatusError):
            status = exc.status_code
            if 300 <= status < 400:
                return f"{host} answered with a redirect ({status}); redirects are not followed."
            if status == 413:
                return (
                    f"{host} rejected the file as too large (HTTP 413). Compress or trim the "
                    "audio, or raise the server's upload limit."
                )
            if status in (401, 403):
                return f"{host} rejected the credentials (HTTP {status}). Check the API key."
        return self._sanitize_error(str(exc), self._api_key)

    def _create(self, client: Any, audio_path: str, config: ASRConfig, *, rich: bool) -> Any:
        from openai import omit

        extra: dict[str, Any] = {"timestamp_granularities": ["word", "segment"]} if rich else {}
        with Path(audio_path).open("rb") as af:
            return client.audio.transcriptions.create(
                model=self._model_name,
                file=af,
                language=omit if config.language == "auto" else config.language,
                response_format="verbose_json" if rich else "json",
                **extra,
            )

    def transcribe(
        self,
        audio_path: str,
        config: ASRConfig,
        progress_callback: Callable[[float, str], None] | None = None,
    ) -> ASRResult:
        """Transcribe an audio file (see ``ASRProvider.transcribe``)."""
        import openai

        from .errors import ASRRateLimitedError
        from .errors import retry_after_of

        if not Path(audio_path).exists():
            raise FileNotFoundError(f"Audio file not found: {audio_path}")

        host = _host_of(self._base_url)
        logger.info(
            "%s transcribe start: host=%s model=%s lang=%s",
            _LABEL,
            host,
            self._model_name,
            config.language,
        )
        client = self._client()
        if progress_callback:
            progress_callback(0.2, f"Transcribing with {self._model_name} on {host}…")

        rung = "verbose_json"
        try:
            try:
                resp = self._create(client, audio_path, config, rich=True)
            except openai.BadRequestError as exc:
                if not any(m in str(exc).lower() for m in _FORMAT_REJECTION_MARKERS):
                    raise
                rung = "json"
                logger.info("%s server rejected verbose_json; retrying once with json", _LABEL)
                resp = self._create(client, audio_path, config, rich=False)
        except openai.RateLimitError as exc:
            sanitized = self._sanitize_error(str(exc), self._api_key)
            logger.warning("%s rate-limited by %s", _LABEL, host)
            raise ASRRateLimitedError(
                f"{_LABEL} endpoint rate limited: {sanitized}",
                provider=_PROVIDER,
                retry_after=retry_after_of(exc),
            ) from exc
        except Exception as exc:
            text = self._failure_text(exc)
            logger.error("%s transcription failed: host=%s: %s", _LABEL, host, text)
            raise RuntimeError(f"{_LABEL} transcription failed: {text}") from exc

        if progress_callback:
            progress_callback(0.85, "Parsing response…")
        segments = parse_openai_segments(resp)
        logger.info("%s transcribe complete: host=%s rung=%s", _LABEL, host, rung)
        if progress_callback:
            progress_callback(1.0, f"{_LABEL} transcription complete")

        return ASRResult(
            segments=segments,
            language=getattr(resp, "language", None) or config.language,
            has_speakers=any(s.speaker for s in segments),
            provider_name=_PROVIDER,
            model_name=self._model_name,
            metadata={"timestamp_granularity": _granularity(segments), "response_format": rung},
        )
