"""``_finalize_turn`` must not run blocking Redis, DB or hook work on the event loop.

It runs from the stream generator's ``finally`` on the API's single event loop, so a
synchronous Redis delete, audit write or completion hook there stalls every stream in
the process (FastAPI "async" docs: blocking work belongs in a threadpool).
"""

from __future__ import annotations

import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.core.enums import LLMProvider
from app.services.chat import persistence
from app.services.chat.turn import ChatTurn


class _FakeLLM:
    config = SimpleNamespace(provider=LLMProvider.OPENAI, model="m")

    def __init__(self, seen: dict[str, int]) -> None:
        self._seen = seen

    def estimate_tokens(self, text: str) -> int:
        self._seen["estimate_tokens"] = threading.get_ident()
        return len(text)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_blocking_steps_run_off_the_loop_thread() -> None:
    loop_thread = threading.get_ident()
    seen: dict[str, int] = {}

    def _record(name: str):
        def _fn(*_a: object, **_k: object) -> None:
            seen[name] = threading.get_ident()

        return _fn

    async def _local(*_a: object, **_k: object) -> bool:
        return True

    turn = ChatTurn()
    turn.answer_parts.append("answer")
    with (
        patch.object(persistence.limits, "clear_cancel", _record("clear_cancel")),
        patch.object(persistence, "fire_message_complete", _record("fire_message_complete")),
        patch.object(persistence, "_audit_message", _record("_audit_message")),
        patch.object(persistence, "_persist_reply", _record("_persist_reply")),
        patch.object(persistence, "is_local_provider_async", _local),
    ):
        await persistence._finalize_turn(
            turn=turn,
            llm=_FakeLLM(seen),
            messages=[{"content": "q"}],
            masked_count=0,
            conversation_id=1,
            conversation_uuid="c",
            assistant_message_uuid="a",
            user_id=1,
            organization_id=None,
            is_first_exchange=False,
            question="q",
            started=0.0,
            use_context=False,
        )

    assert set(seen) == {
        "estimate_tokens",
        "clear_cancel",
        "fire_message_complete",
        "_audit_message",
        "_persist_reply",
    }
    on_loop = sorted(name for name, tid in seen.items() if tid == loop_thread)
    assert on_loop == []
