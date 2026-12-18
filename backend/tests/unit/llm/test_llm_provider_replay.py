"""Groq, Gemini, Vertex AI and Tinfoil against replayed vendor responses (plan section 16.2).

Each provider's recorded (or documented-shape) responses are served by a real local HTTP
server, and the production client talks to it over the production dial path. What this proves
that a unit test of the registry cannot: the URL the registry builds is the URL the vendor
serves, the key reaches the wire in the vendor's header shape, the payload carries nothing the
vendor rejects, each stream dialect ends cleanly (Gemini and Vertex have no documented
``[DONE]``), and an error status becomes an error instead of an empty answer.

Fixtures marked ``recorded: false`` in their ``meta.json`` are hand-built from the vendor docs
until the opt-in live test (``test_llm_providers_live.py --record``) replaces them.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from google.auth.credentials import Credentials
from urllib3.util.retry import Retry

from app.core.config import settings
from app.core.enums import LLMProvider
from app.core.exceptions import LLMResponseError
from app.core.llm_providers import spec
from app.services.llm import llm_budget
from app.services.llm import llm_vertex_auth
from app.services.llm.llm_service import LLMService
from app.services.llm.llm_types import LLMConfig
from tests.fixtures.llm_provider_replay import FIXTURES
from tests.fixtures.llm_provider_replay import ReplayServer
from tests.fixtures.llm_stream_helpers import drain

KEY = "replay-key-1234567890"
#: Provider value -> the model its fixtures were built for.
MODEL = {
    "groq": "openai/gpt-oss-120b",
    "gemini": "gemini-3.8-flash",
    "vertex": "google/gemini-3.8-flash",
    "tinfoil": "gpt-oss-120b",
}
#: What each vendor's base URL looks like once pointed at the stub (path included, because the
#: path is what the registry's URL builder must get right).
BASE_PATH = {
    "groq": "/openai/v1",
    "gemini": "/v1beta/openai/",
    "vertex": "/v1/projects/replay-project/locations/global/endpoints/openapi",
    "tinfoil": "/v1",
}
CHAT_PATH = {
    "groq": "/openai/v1/chat/completions",
    "gemini": "/v1beta/openai/chat/completions",
    "vertex": "/v1/projects/replay-project/locations/global/endpoints/openapi/chat/completions",
    "tinfoil": "/v1/chat/completions",
}
#: Streams that end with the ``[DONE]`` sentinel; Gemini and Vertex document none.
ENDS_WITH_DONE = {"groq": True, "gemini": False, "vertex": False, "tinfoil": True}


def _registered() -> list[LLMProvider]:
    known = {p.value for p in LLMProvider}
    return [LLMProvider(v) for v in MODEL if v in known and (FIXTURES / v).is_dir()]


PROVIDERS = _registered()
MESSAGES = [{"role": "user", "content": "Say hello."}]
ADC_TOKEN = "ya29.replay-adc-token"


class _StubCredentials(Credentials):
    """ADC stand-in: no token until refreshed, then ``ADC_TOKEN`` with no expiry."""

    def refresh(self, request: object) -> None:
        self.token = ADC_TOKEN


def test_every_fixture_set_belongs_to_a_registered_provider() -> None:
    """A fixture directory whose provider is not registered would be silently never replayed."""
    on_disk = {d.name for d in FIXTURES.iterdir() if d.is_dir()}
    assert on_disk
    assert on_disk == {p.value for p in PROVIDERS}


@dataclass
class World:
    """A replay server plus a service pointed at it."""

    server: ReplayServer
    service: LLMService
    provider: LLMProvider
    #: What the vendor must receive as the bearer: the API key, or Vertex's ADC access token.
    secret: str


@pytest.fixture(autouse=True)
def _allow_local_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "LLM_ALLOW_PRIVATE_ENDPOINTS", True)
    monkeypatch.setattr(
        llm_vertex_auth,
        "default_token_source",
        llm_vertex_auth.AdcTokenSource(resolver=_StubCredentials),
    )


@pytest.fixture(params=PROVIDERS, ids=[p.value for p in PROVIDERS])
def world(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    provider: LLMProvider = request.param
    signs_in_with_adc = spec(provider).auth.value == "gcp_adc"
    secret = ADC_TOKEN if signs_in_with_adc else KEY
    server = ReplayServer(provider.value, expected_bearer=secret).start()
    try:
        service = LLMService(
            LLMConfig(
                provider=provider,
                model=MODEL[provider.value],
                api_key=None if signs_in_with_adc else KEY,
                base_url=server.url + BASE_PATH[provider.value],
                max_tokens=8192,
            )
        )
        # One attempt: the 429 test must not sit through the production backoff.
        service._retry_strategy = Retry(total=0)
        monkeypatch.setattr(service, "_reserve_budget", lambda m, kw: llm_budget.NO_RESERVATION)
        yield World(server, service, provider, secret)
    finally:
        server.stop()


def test_fixtures_declare_whether_they_are_real_captures(world: World) -> None:
    meta = world.server.meta()
    assert isinstance(meta["recorded"], bool)
    assert meta["sources"], "every fixture set names the vendor page it was built from"


def test_chat_goes_to_the_vendors_path_with_the_key_in_the_vendors_header(world: World) -> None:
    response = world.service.chat_completion(MESSAGES, enforce_budget=False)

    assert response.content == "Hello from the replay."
    (sent,) = world.server.chat_requests()
    assert sent.path == CHAT_PATH[world.provider.value]
    assert sent.headers["authorization"] == f"Bearer {world.secret}"
    assert sent.body is not None
    assert sent.body["model"] == MODEL[world.provider.value]
    assert sent.body["stream"] is False


def test_the_payload_carries_no_parameter_the_vendor_rejects(world: World) -> None:
    world.service.chat_completion(
        MESSAGES, enforce_budget=False, temperature=0.0, top_p=0.5, frequency_penalty=0.1
    )

    (sent,) = world.server.chat_requests()
    assert sent.body is not None
    assert not (set(sent.body) & spec(world.provider).rejected_params)
    assert all("name" not in m for m in sent.body["messages"])


def test_a_stream_yields_the_text_then_exactly_one_done(world: World) -> None:
    events = drain(world.service.chat_completion_stream(MESSAGES))

    assert "".join(e.text for e in events if e.type == "delta") == "Hello from the replay."
    assert [e.type for e in events].count("done") == 1
    assert events[-1].type == "done"
    assert events[-1].finish_reason == "stop"
    assert not [e for e in events if e.type == "error"]


def test_stream_options_are_sent_only_when_the_spec_says_the_vendor_accepts_them(
    world: World,
) -> None:
    drain(world.service.chat_completion_stream(MESSAGES))

    (sent,) = world.server.chat_requests()
    assert sent.body is not None
    assert sent.body["stream"] is True
    accepted = spec(world.provider).accepts_stream_usage_option
    assert ("stream_options" in sent.body) is accepted


def test_the_stream_ends_cleanly_with_or_without_a_done_sentinel(world: World) -> None:
    """Gemini and Vertex document no ``[DONE]``; the stream closing is the end."""
    assert world.server.meta()["stream_ends_with_done"] is ENDS_WITH_DONE[world.provider.value]
    wire = world.server.fixture_bytes("stream.sse") or b""
    assert wire.rstrip().endswith(b"data: [DONE]") is ENDS_WITH_DONE[world.provider.value]

    events = drain(world.service.chat_completion_stream(MESSAGES))

    assert events[-1].type == "done"


def test_a_wrong_key_is_answered_401_and_surfaces_as_an_error(world: World) -> None:
    world.server.expected_bearer = "some-other-credential"

    with pytest.raises(LLMResponseError):
        world.service.chat_completion(MESSAGES, enforce_budget=False)
    events = drain(world.service.chat_completion_stream(MESSAGES))
    assert events[-1].type == "error"
    assert not events[-1].transient
    assert not [e for e in events if e.type == "delta"]


def test_a_rate_limit_is_a_transient_stream_error(world: World) -> None:
    world.server.mode = "429"

    events = drain(world.service.chat_completion_stream(MESSAGES))

    assert events[-1].type == "error"
    assert events[-1].transient is True
    assert [e.type for e in events].count("done") == 0


def test_the_request_never_carries_the_key_in_the_url_or_body(world: World) -> None:
    world.service.chat_completion(MESSAGES, enforce_budget=False)

    (sent,) = world.server.chat_requests()
    assert world.secret not in sent.path
    assert world.secret not in json.dumps(sent.body)


#: Vendors with a models list; Vertex's compatibility endpoint documents none (its connection
#: test is a real generation, see ``test_llm_vertex_wiring.py``).
LISTED = [p for p in PROVIDERS if spec(p).discovery.value != "none"]


@pytest.mark.parametrize("world", LISTED, indirect=True, ids=[p.value for p in LISTED])
def test_the_connection_test_reads_the_list_then_asks_the_model_and_health_only_reads_the_list(
    world: World,
) -> None:
    ok, message = world.service.validate_connection()

    assert ok, message
    assert [(r.method, r.path.rsplit("/", 1)[-1]) for r in world.server.requests] == [
        ("GET", "models"),
        ("POST", "completions"),
    ]
    (asked,) = world.server.chat_requests()
    assert asked.body is not None and asked.body["model"] == MODEL[world.provider.value]

    world.server.requests.clear()
    assert world.service.health_check() is True
    assert [(r.method, r.path.rsplit("/", 1)[-1]) for r in world.server.requests] == [
        ("GET", "models")
    ]
