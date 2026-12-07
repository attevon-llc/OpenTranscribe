"""The bring-your-own OpenAI-compatible ASR provider against the engine's own facade (#883, AC2).

``tests/unit`` drives ``OpenAICompatibleProvider`` against a fake. This is the one place a real
server answers: the engine's OpenAI audio facade (``POST /v1/audio/transcriptions``) with
``response_format=verbose_json`` and ``timestamp_granularities[]=word,segment``, per the OpenAI
reference https://platform.openai.com/docs/api-reference/audio/createTranscription.

Two cases, neither able to pass vacuously:

* flag on: the real engine transcribes the committed ``fox_speech.wav``; the assertions need the
  spoken words, word times inside the clip, and the ``verbose_json`` rung (no fallback to plain
  ``json``, which carries no word times).
* flag off: the SSRF guard (``endpoint_guard``) refuses the engine's private address at
  construction, before a client exists. A precondition asserts the address really is private,
  so on a public address the test fails instead of passing for the wrong reason.

Needs a stack started with the engine and a transcription model. FAILS without one: an absent
engine is a broken stack. Pending wave run.

    cd backend && pytest -m integration tests/integration/test_openai_compatible_engine_facade.py -v
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import requests

from app.core.config import settings
from app.core.env import env_str
from app.core.exceptions import ASRConfigurationError

pytestmark = pytest.mark.integration

_FOX = Path(__file__).resolve().parents[1] / "fixtures" / "media" / "fox_speech.wav"
_CLIP_SECONDS = 3.0
# The facade documents "whisper-1" as naming its default transcription model.
_MODEL = env_str("OT_ENGINE_ASR_MODEL", "whisper-1")


@pytest.fixture(scope="module")
def facade() -> tuple[str, str]:
    """The engine's HTTP base URL and its internal secret, used as the bearer key."""
    from app.engine_client.client import engine_registered
    from app.engine_client.http_auth import engine_secret
    from app.services.embeddings.endpoint import engine_base_url

    assert engine_registered(), "no engine is registered (OT_ENGINE_INTERNAL_SECRET_FILE)"
    secret = engine_secret()
    assert secret, "the engine secret file is empty"
    base = engine_base_url()
    models = requests.get(
        f"{base}/v1/models", headers={"Authorization": f"Bearer {secret}"}, timeout=10
    )
    assert models.status_code == 200, f"engine facade not serving /v1/models: {models.status_code}"
    return base, secret


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+", text.lower()))


def test_engine_facade_transcribes_with_word_times(facade, monkeypatch):
    from app.services.asr.openai_compatible_provider import OpenAICompatibleProvider
    from app.services.asr.types import ASRConfig

    base, secret = facade
    monkeypatch.setattr(settings, "ASR_ALLOW_PRIVATE_ENDPOINTS", True)
    provider = OpenAICompatibleProvider(secret, _MODEL, base)

    result = provider.transcribe(str(_FOX), ASRConfig(language="en"))

    spoken = _words(" ".join(s.text for s in result.segments))
    assert {"quick", "brown", "fox"} <= spoken, f"engine did not transcribe the clip: {spoken}"
    assert result.metadata["response_format"] == "verbose_json"
    assert result.metadata["timestamp_granularity"] == "word"
    words = [w for s in result.segments for w in s.words]
    assert len(words) >= 5
    assert all(0.0 <= w.start < w.end <= _CLIP_SECONDS + 0.5 for w in words)
    assert [w.start for w in words] == sorted(w.start for w in words)
    assert result.has_speakers is False, "a facade without diarization must not invent speakers"


def test_ssrf_guard_refuses_the_private_engine_address_before_any_request(facade, monkeypatch):
    from app.services.asr.openai_compatible_provider import OpenAICompatibleProvider
    from app.utils.url_validation import is_safe_url

    base, secret = facade
    monkeypatch.setattr(settings, "ASR_ALLOW_PRIVATE_ENDPOINTS", False)
    safe, _ = is_safe_url(base, allow_private=False)
    assert not safe, f"{base} is publicly routable; the guard has nothing to refuse here"

    def _no_client(self):
        raise AssertionError("a client was built for a refused endpoint")

    monkeypatch.setattr(OpenAICompatibleProvider, "_client", _no_client)
    with pytest.raises(ASRConfigurationError, match="ASR_ALLOW_PRIVATE_ENDPOINTS"):
        OpenAICompatibleProvider(secret, _MODEL, base)
