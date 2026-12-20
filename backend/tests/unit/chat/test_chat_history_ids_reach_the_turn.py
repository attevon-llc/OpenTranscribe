"""The ids of the answers replayed as history reach the turn that is persisted (issue #1213).

``persistence._persist_reply`` links the new answer to the recordings those earlier answers drew
on; that only works if ``stream_reply`` hands the ids to the ``ChatTurn`` it finalizes.
"""

from __future__ import annotations

from contextlib import contextmanager

import pytest

from app.services.chat import service as chat_service
from app.services.chat.settings import ChatSettings
from app.services.chat.turn import ChatTurn
from tests.fixtures.chat_stream_fakes import FakeLLM
from tests.fixtures.chat_stream_fakes import stub_policy_and_cancel

pytestmark = pytest.mark.unit


@contextmanager
def _fake_session_scope():
    yield object()


async def _finalized_turn(monkeypatch, **extra) -> ChatTurn:
    seen: list[ChatTurn] = []
    monkeypatch.setattr("app.db.session_utils.session_scope", _fake_session_scope)
    monkeypatch.setattr(
        chat_service, "_prepare_context", lambda **_kwargs: ([], {}, None, None, "", "")
    )
    stub_policy_and_cancel(monkeypatch)

    async def _capture(**kwargs):
        seen.append(kwargs["turn"])

    monkeypatch.setattr(chat_service, "_finalize_turn", _capture)
    stream = chat_service.ChatService.stream_reply(
        conversation_id=1,
        conversation_uuid="conv-uuid",
        user_id=1,
        organization_id=None,
        question="q",
        history=[{"role": "assistant", "content": "earlier"}],
        file_uuids=None,
        speakers=[],
        settings=ChatSettings(),
        use_context=True,
        system_prompt="SYS",
        search_mode="hybrid",
        temperature=None,
        max_tokens=None,
        top_p=None,
        llm=FakeLLM(),
        assistant_message_uuid="00000000-0000-0000-0000-0000000000aa",
        user_message_uuid="00000000-0000-0000-0000-0000000000bb",
        is_first_exchange=False,
        **extra,
    )
    async for _frame in stream:
        pass
    (turn,) = seen
    return turn


@pytest.mark.asyncio
async def test_the_replayed_message_ids_are_on_the_finalized_turn(monkeypatch):
    turn = await _finalized_turn(monkeypatch, history_message_ids=[41, 42])

    assert list(turn.history_message_ids) == [41, 42]


@pytest.mark.asyncio
async def test_a_turn_without_history_carries_no_ids(monkeypatch):
    turn = await _finalized_turn(monkeypatch)

    assert list(turn.history_message_ids) == []
