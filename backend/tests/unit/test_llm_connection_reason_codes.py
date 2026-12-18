"""``Test connection`` names the CLASS of every failure (plan section 9.2 step 4).

The settings UI shows its own localized sentence for ``reason_code`` and never the provider's
text. Each case below stubs only the network edge (the pinned target and the session that dials
it), so the real ``LLMService.diagnose_connection`` decides the class.
"""

from __future__ import annotations

import contextlib
from types import SimpleNamespace

import pytest
import requests

from app.core.enums import LLMTestReason
from app.services.llm import bedrock_settings
from app.services.llm.llm_service import LLMService
from app.services.llm.llm_types import LLMConfig
from app.services.llm.llm_types import LLMProvider
from app.services.llm.llm_vertex_auth import AdcCredentialsError


class _Session:
    """The models-list GET answers ``status``/``error``; the completion POST answers ``completion``."""

    def __init__(
        self,
        status: int | None = None,
        error: Exception | None = None,
        completion: int | Exception = 200,
        posts: list[dict] | None = None,
    ):
        self._status, self._error = status, error
        self._completion = completion
        self._posts = posts if posts is not None else []

    def get(self, *_args, **_kwargs):
        if self._error is not None:
            raise self._error
        return SimpleNamespace(status_code=self._status)

    def post(self, *_args, **kwargs):
        self._posts.append(kwargs["json"])
        if isinstance(self._completion, Exception):
            raise self._completion
        return SimpleNamespace(status_code=self._completion)


@pytest.fixture
def dial(monkeypatch):
    """Make the models-list GET answer ``status`` or raise ``error``."""

    def _dial(
        status: int | None = None,
        error: Exception | None = None,
        completion: int | Exception = 200,
    ) -> list[dict]:
        posts: list[dict] = []
        target = SimpleNamespace(url="https://llm.example/v1/models", headers={})
        monkeypatch.setattr(
            "app.utils.url_validation.resolve_pinned_target", lambda *_a, **_k: (target, "")
        )

        @contextlib.contextmanager
        def _session(_target):
            yield _Session(status, error, completion, posts)

        monkeypatch.setattr("app.utils.url_validation.pinned_requests_session", _session)
        return posts

    return _dial


def _check(provider=LLMProvider.OPENAI, api_key="sk-test", base_url="https://llm.example/v1"):
    service = LLMService(
        LLMConfig(provider=provider, model="m", api_key=api_key, base_url=base_url)
    )
    try:
        return service.diagnose_connection()
    finally:
        service.close()


def test_a_working_endpoint_has_no_reason(dial):
    dial(status=200)
    check = _check()
    assert (check.success, check.reason) == (True, None)


def test_the_chosen_model_is_asked_for_one_token(dial):
    posts = dial(status=200)
    _check()
    assert len(posts) == 1
    assert posts[0]["model"] == "m"
    assert 1 in (posts[0].get("max_tokens"), posts[0].get("max_completion_tokens"))


@pytest.mark.parametrize(
    ("completion", "reason"),
    [
        (404, LLMTestReason.MODEL_NOT_FOUND),
        (401, LLMTestReason.AUTH_FAILED),
        (429, LLMTestReason.RATE_LIMITED),
        (500, LLMTestReason.PROVIDER_ERROR),
    ],
)
def test_a_model_that_will_not_answer_fails_even_though_the_list_worked(dial, completion, reason):
    dial(status=200, completion=completion)
    check = _check()
    assert (check.success, check.reason) == (False, reason)


def test_a_completion_timeout_is_named(dial):
    dial(status=200, completion=requests.exceptions.ReadTimeout("x"))
    assert _check().reason is LLMTestReason.TIMEOUT


def test_the_model_is_not_asked_when_the_list_already_failed(dial):
    posts = dial(status=401)
    assert _check().reason is LLMTestReason.AUTH_FAILED
    assert posts == []


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (401, LLMTestReason.AUTH_FAILED),
        (403, LLMTestReason.AUTH_FAILED),
        (404, LLMTestReason.ENDPOINT_NOT_FOUND),
        (429, LLMTestReason.RATE_LIMITED),
        (402, LLMTestReason.QUOTA_EXCEEDED),
        (500, LLMTestReason.PROVIDER_ERROR),
    ],
)
def test_a_status_answer_is_named_by_class(dial, status, reason):
    dial(status=status)
    check = _check()
    assert (check.success, check.reason) == (False, reason)


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (requests.exceptions.ConnectTimeout("x"), LLMTestReason.TIMEOUT),
        (requests.exceptions.ReadTimeout("x"), LLMTestReason.TIMEOUT),
        (requests.exceptions.ConnectionError("x"), LLMTestReason.UNREACHABLE),
        (requests.exceptions.SSLError("x"), LLMTestReason.UNREACHABLE),
        (RuntimeError("something odd"), LLMTestReason.UNKNOWN),
    ],
)
def test_a_dial_error_is_named_by_class(dial, error, reason):
    dial(error=error)
    assert _check().reason is reason


def test_missing_google_credentials_are_named_with_the_fixed_sentence(dial):
    dial(error=AdcCredentialsError("Google Cloud credentials are not available on this server."))
    check = _check()
    assert check.success is False
    assert check.reason is LLMTestReason.ADC_UNAVAILABLE
    assert check.message == "Google Cloud credentials are not available on this server."


def test_a_blank_key_is_named_before_any_request(dial):
    dial(status=200)
    check = _check(api_key="")
    assert (check.success, check.reason) == (False, LLMTestReason.KEY_REQUIRED)


def test_a_blocked_private_endpoint_is_named(monkeypatch):
    monkeypatch.setattr(
        "app.utils.url_validation.resolve_pinned_target", lambda *_a, **_k: (None, "private")
    )
    check = _check(provider=LLMProvider.VLLM, api_key="", base_url="http://10.0.0.5:8000/v1")
    assert (check.success, check.reason) == (False, LLMTestReason.ENDPOINT_BLOCKED)


def test_the_reason_never_carries_provider_text(dial):
    dial(error=requests.exceptions.ConnectionError("secret-host.internal refused sk-live-abc"))
    check = _check()
    assert check.reason is LLMTestReason.UNREACHABLE
    assert "secret-host" not in check.reason.value


def test_every_bedrock_sentence_has_a_reason():
    assert set(bedrock_settings.FAILURE_REASONS) == set(bedrock_settings.FAILURE_MESSAGES)
