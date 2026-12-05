"""OpenAI-compatible BYO ASR provider (#883): real SDK, ``httpx.MockTransport`` underneath.

The request shape is asserted on the wire (multipart body, path), not on a MagicMock of the
SDK. DNS is stubbed by ``stub_public_dns``; nothing leaves the host.
"""

from __future__ import annotations

from collections.abc import Callable

import httpx2 as httpx
import openai
import pytest

from app.core.config import settings
from app.core.exceptions import ASRConfigurationError
from app.services.asr import openai_compatible_provider as module
from app.services.asr.errors import ASRRateLimitedError
from app.services.asr.openai_compatible_provider import OpenAICompatibleProvider
from app.services.asr.types import ASRConfig
from tests.helpers import stub_public_dns

_BASE = "https://asr.example.com"
_KEY = "sk-live-secret-1234567890"  # gitleaks:allow

_VERBOSE = {
    "text": "hi there you",
    "language": "english",
    "duration": 2.0,
    "segments": [
        {"id": 0, "start": 0.0, "end": 1.0, "text": "hi there", "avg_logprob": -0.1},
        {"id": 1, "start": 1.0, "end": 2.0, "text": "you", "speaker": "Speaker 1"},
    ],
    "words": [
        {"word": "hi", "start": 0.0, "end": 0.4},
        {"word": "there", "start": 0.5, "end": 0.9},
        {"word": "you", "start": 1.2, "end": 1.8},
    ],
}


@pytest.fixture(autouse=True)
def _public_dns(monkeypatch):
    stub_public_dns(monkeypatch, domain="asr.example.com")
    monkeypatch.setattr(settings, "ASR_ALLOW_PRIVATE_ENDPOINTS", False, raising=False)


@pytest.fixture
def audio(tmp_path):
    path = tmp_path / "a.wav"
    path.write_bytes(b"RIFF....WAVEfmt ")
    return str(path)


def _wire(monkeypatch, handler: Callable[[httpx.Request], httpx.Response]) -> list[httpx.Request]:
    """Put a MockTransport under the provider's own client factory (redirects stay off) through a MockTransport."""
    seen: list[httpx.Request] = []
    real = module._http_client

    def recording(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    monkeypatch.setattr(
        module, "_http_client", lambda **kw: real(transport=httpx.MockTransport(recording), **kw)
    )
    return seen


def _provider(base=_BASE, key: str | None = _KEY) -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider(key, "whisper-large-v3", base)


def test_request_shape_and_word_alignment(monkeypatch, audio):
    seen = _wire(monkeypatch, lambda r: httpx.Response(200, json=_VERBOSE))
    result = _provider().transcribe(audio, ASRConfig(language="en"))

    (request,) = seen
    assert request.url.path == "/v1/audio/transcriptions"
    body = request.content.decode("latin-1")
    assert 'name="response_format"\r\n\r\nverbose_json' in body
    assert body.count('name="timestamp_granularities[]"') == 2
    assert 'name="timestamp_granularities[]"\r\n\r\nword' in body
    assert 'name="timestamp_granularities[]"\r\n\r\nsegment' in body
    assert 'name="model"\r\n\r\nwhisper-large-v3' in body
    assert 'name="language"\r\n\r\nen' in body
    assert request.headers["authorization"] == f"Bearer {_KEY}"

    first, second = result.segments
    assert [w.word for w in first.words] == ["hi", "there"]
    assert [w.word for w in second.words] == ["you"]
    assert result.has_speakers is True and second.speaker is not None
    assert result.metadata["timestamp_granularity"] == "word"
    assert result.provider_name == "openai_compatible"


def test_v1_url_is_kept_and_root_gets_v1(monkeypatch, audio):
    seen = _wire(monkeypatch, lambda r: httpx.Response(200, json=_VERBOSE))
    _provider(f"{_BASE}/v1/").transcribe(audio, ASRConfig())
    _provider(f"{_BASE}/proxy/openai").transcribe(audio, ASRConfig())
    assert [r.url.path for r in seen] == [
        "/v1/audio/transcriptions",
        "/proxy/openai/audio/transcriptions",
    ]
    assert b'name="language"' not in seen[0].content


def test_blank_key_sends_a_placeholder(monkeypatch, audio):
    seen = _wire(monkeypatch, lambda r: httpx.Response(200, json=_VERBOSE))
    _provider(key=None).transcribe(audio, ASRConfig())
    assert seen[0].headers["authorization"] == "Bearer not-needed"


def test_plain_server_without_speakers_reports_none(monkeypatch, audio):
    plain = {"text": "hello", "segments": [{"start": 0.0, "end": 1.0, "text": "hello"}]}
    _wire(monkeypatch, lambda r: httpx.Response(200, json=plain))
    result = _provider().transcribe(audio, ASRConfig())
    assert result.has_speakers is False
    assert result.metadata["timestamp_granularity"] == "segment"
    assert _provider().supports_diarization() is False


def test_unsupported_format_retries_once_with_json(monkeypatch, audio):
    def handler(request):
        if b"verbose_json" in request.content:
            return httpx.Response(
                400, json={"error": {"message": "unsupported response_format verbose_json"}}
            )
        return httpx.Response(200, json={"text": "only text"})

    seen = _wire(monkeypatch, handler)
    result = _provider().transcribe(audio, ASRConfig())
    assert len(seen) == 2
    assert b'name="response_format"\r\n\r\njson' in seen[1].content
    assert b"timestamp_granularities" not in seen[1].content
    assert result.metadata == {"timestamp_granularity": "none", "response_format": "json"}
    assert result.segments[0].text == "only text"


def test_unrelated_400_is_not_retried(monkeypatch, audio):
    seen = _wire(
        monkeypatch, lambda r: httpx.Response(400, json={"error": {"message": "bad audio"}})
    )
    with pytest.raises(RuntimeError):
        _provider().transcribe(audio, ASRConfig())
    assert len(seen) == 1


def test_rate_limit_carries_retry_after(monkeypatch, audio):
    _wire(
        monkeypatch,
        lambda r: httpx.Response(
            429, headers={"retry-after": "17"}, json={"error": {"message": "slow down"}}
        ),
    )
    with pytest.raises(ASRRateLimitedError) as caught:
        _provider().transcribe(audio, ASRConfig())
    assert caught.value.retry_after == 17


def test_auth_failure_message_never_contains_the_key(monkeypatch, audio):
    _wire(
        monkeypatch,
        lambda r: httpx.Response(401, json={"error": {"message": f"bad key {_KEY}"}}),
    )
    with pytest.raises(RuntimeError) as caught:
        _provider().transcribe(audio, ASRConfig())
    assert _KEY not in str(caught.value)
    assert "asr.example.com" in str(caught.value)


def test_413_gets_a_clear_message(monkeypatch, audio):
    _wire(monkeypatch, lambda r: httpx.Response(413, text="Payload Too Large"))
    with pytest.raises(RuntimeError, match="too large"):
        _provider().transcribe(audio, ASRConfig())


def test_redirect_to_a_metadata_address_is_not_followed(monkeypatch, audio):
    def handler(request):
        if request.url.host == "169.254.169.254":
            return httpx.Response(200, json=_VERBOSE)
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/"})

    seen = _wire(monkeypatch, handler)
    with pytest.raises(RuntimeError, match="redirect"):
        _provider().transcribe(audio, ASRConfig())
    assert [r.url.host for r in seen] == ["asr.example.com"]


@pytest.mark.parametrize(
    "base",
    ["", "   ", "ftp://x", "http://", "http://u:p@asr.example.com", "http://127.0.0.1:9000"],
)
def test_bad_base_url_raises_before_any_client_is_built(monkeypatch, base):
    def boom(*a, **k):
        raise AssertionError("a client was constructed for a refused URL")

    monkeypatch.setattr(openai, "OpenAI", boom)
    monkeypatch.setattr(module, "_http_client", boom)
    with pytest.raises(ASRConfigurationError):
        OpenAICompatibleProvider(None, "m", base)


def test_blank_model_is_refused():
    with pytest.raises(ASRConfigurationError, match="model name"):
        OpenAICompatibleProvider(None, "  ", _BASE)


def test_private_endpoint_refusal_names_the_flag():
    with pytest.raises(ASRConfigurationError, match="ASR_ALLOW_PRIVATE_ENDPOINTS"):
        OpenAICompatibleProvider(None, "m", "http://192.168.1.2:8000")


def test_validate_connection_tolerates_a_missing_models_route(monkeypatch):
    _wire(monkeypatch, lambda r: httpx.Response(404, json={"error": {"message": "nope"}}))
    ok, message, _ms = _provider().validate_connection()
    assert ok is True and "/models" in message


def test_validate_connection_reports_a_bad_key(monkeypatch):
    _wire(monkeypatch, lambda r: httpx.Response(401, json={"error": {"message": _KEY}}))
    ok, message, _ms = _provider().validate_connection()
    assert ok is False and _KEY not in message
