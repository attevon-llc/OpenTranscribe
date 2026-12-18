"""User-supplied hostnames are resolved off the event loop, with a bound (B2/B9).

An ``async def`` route runs on the API's event loop, which serves every request,
WebSocket and SSE stream in the process. ``socket.getaddrinfo`` blocks for as long as
the system resolver takes (resolv.conf default: 5 s per attempt, 2 attempts, per
search domain), so a hostname under a DNS zone that answers slowly stalled the whole
process each time a user asked for it. Two such paths:

* model discovery (``GET /api/llm-settings/{ollama,openai-compatible}/models``) takes
  ``base_url`` as a query parameter from any active user;
* the chat turn teardown classifies the saved LLM endpoint as local or remote.

The fake resolver below records whether it was called on a thread that is running an
event loop. ``asyncio.get_running_loop()`` raises in an executor thread, so "no running
loop here" is exactly "not on the loop", independent of which thread the test uses.
"""

from __future__ import annotations

import asyncio
import socket
import threading
from typing import Any

import pytest

from app.services.chat.turn import ChatTurn
from app.utils.url_validation import resolve_pinned_target_async
from app.utils.url_validation import resolve_public_addresses_async

PUBLIC_ADDRESS = "93.184.216.34"


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


@pytest.fixture
def recording_resolver(monkeypatch):
    """Answer ``*.example`` with one public address and record where it ran.

    Any other lookup (the Redis or database client during teardown) fails at once, so
    nothing dials out and only the hostnames under test are recorded.
    """
    calls: list[tuple[str, bool]] = []

    def fake_getaddrinfo(host, port, *args, **kwargs):
        if not str(host).endswith(".example"):
            raise socket.gaierror(socket.EAI_NONAME, "test resolver: unknown host")
        calls.append((str(host), _on_event_loop()))
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_ADDRESS, int(port or 0)))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    return calls


def test_model_discovery_pin_does_not_resolve_on_the_event_loop(recording_resolver):
    from app.api.endpoints.llm.llm_endpoint_safety import _pin_llm_endpoint

    target = asyncio.run(_pin_llm_endpoint("http://models.slow-zone.example/api/tags", "test"))

    assert target.address == PUBLIC_ADDRESS
    assert recording_resolver == [("models.slow-zone.example", False)], (
        "the discovery routes resolved a user-supplied hostname on the event loop"
    )


def test_chat_turn_teardown_does_not_resolve_on_the_event_loop(recording_resolver, monkeypatch):
    """Drives the real ``_finalize_turn``; only the completion hook is captured."""
    from app.services.chat import persistence

    class _Provider(str):
        @property
        def value(self) -> str:
            return str(self)

    class _Config:
        provider = _Provider("custom")
        model = "m"
        base_url = "http://llm.slow-zone.example/v1"
        config_id = None

    class _LLM:
        config = _Config()

        def estimate_tokens(self, text: str) -> int:
            return len(text)

    captured: list[Any] = []
    monkeypatch.setattr(persistence, "fire_message_complete", captured.append)

    turn = ChatTurn()
    turn.answer_parts.append("answer")
    asyncio.run(
        persistence._finalize_turn(
            turn=turn,
            llm=_LLM(),
            messages=[{"role": "user", "content": "q"}],
            masked_count=0,
            conversation_id=1,
            conversation_uuid="conv-uuid",
            assistant_message_uuid="msg-uuid",
            user_id=1,
            organization_id=None,
            is_first_exchange=False,
            question="q",
            started=0.0,
            use_context=True,
        )
    )

    assert len(captured) == 1
    assert captured[0].local is False, "a public endpoint is remote"
    assert recording_resolver == [("llm.slow-zone.example", False)], (
        "the chat teardown resolved the saved LLM hostname on the event loop"
    )


@pytest.fixture
def hanging_resolver(monkeypatch):
    """A lookup that does not return until the test releases it."""
    release = threading.Event()

    def fake_getaddrinfo(host, port, *args, **kwargs):
        release.wait(timeout=30)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_ADDRESS, int(port or 0)))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    yield release
    release.set()


async def _call_then_release(release: threading.Event, call):
    """Await *call*, note whether the lookup was still blocked, then let it finish.

    Released inside the loop because ``asyncio.run`` waits for the default executor's
    threads when it shuts down.
    """
    result = await call
    still_blocked = not release.is_set()
    release.set()
    return result, still_blocked


def test_async_resolution_gives_up_at_its_bound(hanging_resolver):
    """The lookup is still blocked when the call returns, so the bound did it."""
    (target, reason), still_blocked = asyncio.run(
        _call_then_release(
            hanging_resolver,
            resolve_pinned_target_async("http://hang.example/", timeout_seconds=0.05),
        )
    )

    assert still_blocked is True
    assert target is None
    assert reason == "DNS lookup timed out for hang.example"


def test_a_timeout_is_not_reported_as_no_such_record(hanging_resolver):
    """``llm_guard`` reads "Cannot resolve hostname" on a dot-free name as local."""
    (addresses, reason), still_blocked = asyncio.run(
        _call_then_release(
            hanging_resolver,
            resolve_public_addresses_async("http://backend:8000/", timeout_seconds=0.05),
        )
    )

    assert still_blocked is True

    assert addresses == []
    assert not reason.startswith("Cannot resolve hostname")


def test_async_resolution_applies_the_same_checks(recording_resolver):
    """Metadata hostnames are refused before any lookup, as in the sync form."""
    target, reason = asyncio.run(
        resolve_pinned_target_async("http://metadata.google.internal/", allow_private=True)
    )

    assert target is None
    assert reason == "Blocked hostname: metadata.google.internal"
    assert recording_resolver == []
