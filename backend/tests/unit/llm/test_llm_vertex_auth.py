"""The Vertex AI access-token source: one refresh, cached failure, bounded, never leaked.

``google-auth`` owns credential lookup and refresh (its user guide, "Application Default
Credentials"); these tests pin the policy this module adds around it (plan section 8.3, 5.4):
nothing resolves at import, a stale token refreshes once under concurrent callers, a failure is
remembered briefly instead of probing the metadata server per request, every google-auth HTTP
call has a short timeout, and no token or upstream message reaches a log or an error.
"""

from __future__ import annotations

import logging
import threading

import pytest
from google.auth.credentials import Credentials
from google.auth.credentials import TokenState
from google.auth.exceptions import DefaultCredentialsError
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request

from app.services.llm import llm_vertex_auth
from app.services.llm.llm_vertex_auth import FAILURE_TTL_S
from app.services.llm.llm_vertex_auth import AdcCredentialsError
from app.services.llm.llm_vertex_auth import AdcTokenSource

SECRET = "ya29.THIS-MUST-NEVER-BE-LOGGED"  # gitleaks:allow - fake fixture value


class _Creds(Credentials):
    """Credentials whose refresh is observable and whose state a test sets."""

    def __init__(self, *, hold: bool = False, fail: Exception | None = None) -> None:
        super().__init__()
        self.refreshes = 0
        self.state_override: TokenState | None = None
        #: With ``hold``, a refresh announces itself and waits to be released, so a test can
        #: stack callers behind it deterministically instead of sleeping.
        self.in_refresh = threading.Event()
        self.release = threading.Event()
        self._hold = hold
        self._fail = fail

    @property
    def token_state(self) -> TokenState:
        return self.state_override or super().token_state

    def refresh(self, request: object) -> None:
        self.refreshes += 1
        if self._hold:
            self.in_refresh.set()
            assert self.release.wait(10), "the test never released the refresh"
        if self._fail is not None:
            raise self._fail
        self.token = f"ya29.token-{self.refreshes}"
        self.state_override = TokenState.FRESH


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_nothing_resolves_at_import() -> None:
    assert llm_vertex_auth.default_token_source._credentials is None


def test_concurrent_callers_cause_one_refresh() -> None:
    creds = _Creds(hold=True)
    resolved: list[int] = []

    def resolver() -> Credentials:
        resolved.append(1)
        return creds

    source = AdcTokenSource(resolver=resolver)
    started = threading.Barrier(17)
    tokens: list[str] = []

    def call() -> None:
        started.wait(10)
        tokens.append(source.token())

    threads = [threading.Thread(target=call) for _ in range(16)]
    for t in threads:
        t.start()
    started.wait(10)
    assert creds.in_refresh.wait(10)
    creds.release.set()
    for t in threads:
        t.join(timeout=10)

    assert creds.refreshes == 1
    assert resolved == [1]
    assert tokens == ["ya29.token-1"] * 16


def test_a_fresh_token_is_reused_and_a_stale_one_refreshes() -> None:
    creds = _Creds()
    source = AdcTokenSource(resolver=lambda: creds)

    assert source.token() == "ya29.token-1"
    assert source.token() == "ya29.token-1"
    assert creds.refreshes == 1

    creds.state_override = TokenState.STALE
    assert source.token() == "ya29.token-2"
    assert creds.refreshes == 2


def test_missing_credentials_fail_with_a_fixed_sentence_and_are_not_reprobed() -> None:
    clock = _Clock()
    calls: list[int] = []

    def resolver() -> Credentials:
        calls.append(1)
        raise DefaultCredentialsError(f"leaky detail {SECRET}")

    source = AdcTokenSource(resolver=resolver, clock=clock)

    with pytest.raises(AdcCredentialsError) as first:
        source.token()
    with pytest.raises(AdcCredentialsError):
        source.token()
    assert calls == [1]
    assert "GOOGLE_APPLICATION_CREDENTIALS" in str(first.value)
    assert SECRET not in str(first.value)

    clock.now += FAILURE_TTL_S + 1
    with pytest.raises(AdcCredentialsError):
        source.token()
    assert calls == [1, 1]


def test_a_failed_refresh_is_remembered_then_retried() -> None:
    clock = _Clock()
    creds = _Creds(fail=RefreshError(f"invalid_grant {SECRET}"))
    source = AdcTokenSource(resolver=lambda: creds, clock=clock)

    for _ in range(3):
        with pytest.raises(AdcCredentialsError):
            source.token()
    assert creds.refreshes == 1

    creds._fail = None
    clock.now += FAILURE_TTL_S + 1
    assert source.token() == "ya29.token-2"
    assert source.status() is True


def test_no_secret_reaches_a_log_or_an_exception(caplog: pytest.LogCaptureFixture) -> None:
    creds = _Creds(fail=RefreshError(f"invalid_grant {SECRET}"))
    source = AdcTokenSource(resolver=lambda: creds)

    with caplog.at_level(logging.DEBUG), pytest.raises(AdcCredentialsError) as caught:
        source.token()

    assert SECRET not in str(caught.value)
    assert caught.value.__cause__ is None
    assert SECRET not in caplog.text
    assert "RefreshError" in caplog.text


def test_status_reports_without_raising() -> None:
    def broken() -> Credentials:
        raise DefaultCredentialsError("no credentials")

    assert AdcTokenSource(resolver=broken).status() is False
    assert AdcTokenSource(resolver=_Creds).status() is True


def test_every_google_auth_http_call_has_a_short_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[float] = []

    def record(
        self: Request, url: str, method: str = "GET", body=None, headers=None, timeout=120, **kw
    ):
        seen.append(timeout)
        return

    monkeypatch.setattr(Request, "__call__", record)
    bounded = llm_vertex_auth._BoundedRequest()

    bounded("https://oauth2.googleapis.com/token", method="POST")
    bounded("http://metadata.google.internal/", timeout=3)

    assert seen == [llm_vertex_auth.REQUEST_TIMEOUT_S, 3]
    assert llm_vertex_auth.REQUEST_TIMEOUT_S <= 10


def test_the_connection_test_reports_missing_credentials_in_a_fixed_sentence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.enums import LLMProvider
    from app.services.llm.llm_service import LLMService
    from app.services.llm.llm_types import LLMConfig

    def broken() -> Credentials:
        raise DefaultCredentialsError(f"nope {SECRET}")

    monkeypatch.setattr(llm_vertex_auth, "default_token_source", AdcTokenSource(resolver=broken))
    service = LLMService(
        LLMConfig(
            provider=LLMProvider.VERTEX,
            model="google/gemini-3.8-flash",
            base_url="https://aiplatform.googleapis.com/v1/projects/p-12345/locations/global/endpoints/openapi",
        )
    )

    ok, message = service.validate_connection()

    assert ok is False
    assert "Google Cloud credentials were not found" in message
    assert SECRET not in message
    assert service.health_check() is False
