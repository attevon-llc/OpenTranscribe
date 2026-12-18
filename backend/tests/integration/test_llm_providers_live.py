"""Opt-in live tests for the Groq, Gemini, Vertex AI and Tinfoil providers (plan section 16.6).

Never run in CI or by the gate (``opt_in_gate`` is deselected there). Run one provider on
purpose, with its credential in the environment:

    RUN_LIVE_LLM_PROVIDER_TESTS=true LIVE_GROQ_API_KEY=... \\
        pytest backend/tests/integration/test_llm_providers_live.py -m "integration and opt_in_gate" -k groq

Credentials: ``LIVE_GROQ_API_KEY``, ``LIVE_GEMINI_API_KEY``, ``LIVE_TINFOIL_API_KEY`` (a paid
Gemini key; see the provider note), and for Vertex the server's Application Default
Credentials plus ``LIVE_VERTEX_PROJECT_ID``. A provider without its credential is skipped with
the reason, so a green run says which vendors it actually reached.

``LIVE_LLM_RECORD=true`` additionally rewrites that provider's ``tests/fixtures/llm_providers``
files from the live responses (ids and the credential scrubbed) and marks them
``recorded: true`` in ``meta.json``; the replay tests then run against real captures.

**The gate for ``accepts_stream_usage_option``:** ``test_a_usage_chunk_arrives_when_asked`` is the
live proof that flips a provider's flag to ``True`` in its registry spec. It is a failing test,
by design, until a vendor is shown to send the chunk.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any

import pytest
import requests

from app.core.enums import LLMProvider
from app.core.exceptions import LLMResponseError
from app.core.llm_providers import effective_base_url
from app.core.llm_providers import spec
from app.services.llm import llm_vertex_auth
from app.services.llm.llm_service import LLMService
from app.services.llm.llm_types import LLMConfig
from tests.fixtures.env_gate import gate_enabled
from tests.fixtures.llm_provider_replay import FIXTURES
from tests.fixtures.llm_stream_helpers import drain

pytestmark = [pytest.mark.integration, pytest.mark.opt_in_gate]

MESSAGES = [{"role": "user", "content": "Reply with the single word: ready"}]
TIMEOUT_S = 60


@dataclass(frozen=True)
class Live:
    """How to reach one vendor for real."""

    provider: LLMProvider
    key_env: str | None
    model: str
    base_url: str | None
    #: Vertex only: the project the live call bills.
    project_env: str | None = None


LIVE = [
    Live(
        LLMProvider.GROQ,
        "LIVE_GROQ_API_KEY",
        "openai/gpt-oss-120b",
        "https://api.groq.com/openai/v1",
    ),
    Live(
        LLMProvider.GEMINI,
        "LIVE_GEMINI_API_KEY",
        "gemini-3.8-flash",
        "https://generativelanguage.googleapis.com/v1beta/openai/",
    ),
    Live(
        LLMProvider.TINFOIL,
        "LIVE_TINFOIL_API_KEY",
        "gpt-oss-120b",
        "https://inference.tinfoil.sh/v1",
    ),
    Live(
        LLMProvider.VERTEX,
        None,
        "google/gemini-3.8-flash",
        None,
        project_env="LIVE_VERTEX_PROJECT_ID",
    ),
]


@dataclass
class Target:
    """A reachable vendor: its service, base URL and the secret its bearer carries."""

    live: Live
    service: LLMService
    base_url: str
    bearer: str


def _bearer(live: Live) -> str:
    if live.key_env is not None:
        return os.environ[live.key_env]
    return llm_vertex_auth.default_token_source.token()


@pytest.fixture(params=LIVE, ids=[x.provider.value for x in LIVE])
def target(request: pytest.FixtureRequest) -> Target:
    live: Live = request.param
    if not gate_enabled("RUN_LIVE_LLM_PROVIDER_TESTS"):
        pytest.skip("RUN_LIVE_LLM_PROVIDER_TESTS is not true")
    if live.key_env is not None and not os.environ.get(live.key_env):
        pytest.skip(f"{live.key_env} is not set")
    if live.project_env is not None:
        if not os.environ.get(live.project_env):
            pytest.skip(f"{live.project_env} is not set")
        if not llm_vertex_auth.default_token_source.status():
            pytest.skip("no Google Application Default Credentials on this machine")
    options = {"project_id": os.environ[live.project_env]} if live.project_env else None
    base_url = effective_base_url(live.provider, live.base_url, options)
    assert base_url
    api_key = os.environ[live.key_env] if live.key_env else None
    service = LLMService(
        LLMConfig(provider=live.provider, model=live.model, api_key=api_key, base_url=base_url)
    )
    return Target(live, service, base_url, _bearer(live))


def _chat_url(target: Target) -> str:
    url = spec(target.live.provider).chat_url(target.base_url)
    assert url
    return url


def _payload(target: Target, **extra: Any) -> dict[str, Any]:
    return {"model": target.live.model, "messages": MESSAGES, "max_tokens": 64, **extra}


def _raw_stream(target: Target, **extra: Any) -> tuple[list[str], str]:
    """The stream's raw lines and bytes as the vendor sent them."""
    response = requests.post(
        _chat_url(target),
        json=_payload(target, stream=True, **extra),
        headers={"Authorization": f"Bearer {target.bearer}"},
        timeout=TIMEOUT_S,
        stream=True,
    )
    response.raise_for_status()
    raw = response.content.decode("utf-8")
    return raw.splitlines(), raw


def test_a_streamed_turn_ends_cleanly(target: Target, record_property: Any) -> None:
    events = drain(target.service.chat_completion_stream(MESSAGES, max_tokens=64))
    lines, _raw = _raw_stream(target)

    assert [e for e in events if e.type == "delta"], "no text arrived"
    assert events[-1].type == "done"
    assert not [e for e in events if e.type == "error"]
    # Facts, not assertions: whether the vendor sends [DONE] and a usage chunk unasked.
    record_property("ends_with_done", any(line.strip() == "data: [DONE]" for line in lines))
    record_property("usage_chunk_unasked", any('"usage"' in line for line in lines))


def test_a_usage_chunk_arrives_when_asked(target: Target) -> None:
    """The live proof behind ``accepts_stream_usage_option=True`` for this vendor."""
    lines, _raw = _raw_stream(target, stream_options={"include_usage": True})

    chunks = [json.loads(ln[5:]) for ln in lines if ln.startswith("data:") and "[DONE]" not in ln]
    assert any(c.get("usage") for c in chunks), "no usage chunk after stream_options.include_usage"


def test_a_non_streamed_call_answers(target: Target) -> None:
    response = target.service.chat_completion(MESSAGES, enforce_budget=False, max_tokens=64)

    assert response.content.strip()


def test_the_models_list_names_the_configured_model(target: Target) -> None:
    provider_spec = spec(target.live.provider)
    url = provider_spec.models_url(target.base_url)
    if url is None:
        pytest.skip("this vendor documents no models list on its compatibility endpoint")
    response = requests.get(
        url, headers={"Authorization": f"Bearer {target.bearer}"}, timeout=TIMEOUT_S
    )
    response.raise_for_status()
    ids = [provider_spec.callable_model_id(m["id"]) for m in response.json()["data"]]

    assert target.live.model in ids


def test_a_bad_credential_is_an_error_not_an_empty_answer(target: Target) -> None:
    bad = LLMService(
        LLMConfig(
            provider=target.live.provider,
            model=target.live.model,
            api_key="live-test-bad-key" if target.live.key_env else None,
            base_url=target.base_url
            if target.live.key_env
            else target.base_url.replace(
                os.environ[target.live.project_env or ""], "no-such-project-zz-1"
            ),
        )
    )

    with pytest.raises(LLMResponseError):
        bad.chat_completion(MESSAGES, enforce_budget=False, max_tokens=8)


# --- recording ----------------------------------------------------------------------------

_ID = re.compile(r'"id":\s*"[^"]+"')


def _scrub(text: str, secret: str) -> str:
    return _ID.sub('"id": "chatcmpl-replay"', text.replace(secret, "<redacted>"))


@pytest.mark.skipif(
    not gate_enabled("LIVE_LLM_RECORD"),
    reason="LIVE_LLM_RECORD is not true (no fixtures rewritten)",
)
def test_record_the_fixtures(target: Target) -> None:
    """Rewrite this vendor's replay fixtures from live responses; the credential never lands."""
    directory = FIXTURES / target.live.provider.value
    headers = {"Authorization": f"Bearer {target.bearer}"}
    captured = []

    chat = requests.post(
        _chat_url(target), json=_payload(target), headers=headers, timeout=TIMEOUT_S
    )
    chat.raise_for_status()
    (directory / "chat.json").write_text(
        _scrub(json.dumps(chat.json(), indent=2), target.bearer) + "\n"
    )
    captured.append("chat.json")

    _lines, raw = _raw_stream(target)
    (directory / "stream.sse").write_text(_scrub(raw, target.bearer).rstrip("\n") + "\n")
    captured.append("stream.sse")

    models_url = spec(target.live.provider).models_url(target.base_url)
    if models_url is not None:
        listing = requests.get(models_url, headers=headers, timeout=TIMEOUT_S)
        listing.raise_for_status()
        (directory / "models.json").write_text(
            _scrub(json.dumps(listing.json(), indent=2), target.bearer) + "\n"
        )
        captured.append("models.json")

    refused = requests.post(
        _chat_url(target),
        json=_payload(target),
        headers={"Authorization": "Bearer bad"},
        timeout=TIMEOUT_S,
    )
    assert refused.ok is False
    (directory / "error_401.json").write_text(
        _scrub(refused.text, target.bearer).rstrip("\n") + "\n"
    )
    captured.append("error_401.json")

    meta = json.loads((directory / "meta.json").read_text())
    meta.update({"recorded": True, "captured": captured})
    meta["stream_ends_with_done"] = "data: [DONE]" in raw
    meta["error_401_status"] = refused.status_code
    (directory / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")
    for written in directory.iterdir():
        assert target.bearer not in written.read_text(), written.name
