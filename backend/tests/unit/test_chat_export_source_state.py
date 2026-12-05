"""The chat export carries the deleted-source policy (issue #1213).

``_render_markdown`` / ``_render_json`` are pure, so the tombstone and the note are pinned here;
the route itself (read policy applied before rendering) is in the wave suite
(``api/test_chat_deleted_source_policy.py``).
"""

from __future__ import annotations

import json

from app.api.endpoints.chat import export
from app.models.chat import SOURCE_STATE_DELETED
from app.models.chat import SOURCE_STATE_WITHDRAWN

_CONV = export._ExportConversation(uuid="c", title="T", created_at=None, scope={})


def _msg(role: str, content: str, state: str | None = None) -> export._ExportMessage:
    return export._ExportMessage(
        uuid="m",
        role=role,
        content=content,
        reasoning_content=None,
        citations=[],
        provider=None,
        model=None,
        created_at=None,
        source_state=state,
    )


def test_a_withdrawn_answer_exports_the_tombstone_and_keeps_the_question():
    body = export._render_markdown(
        _CONV, [_msg("user", "What was decided?"), _msg("assistant", "", SOURCE_STATE_WITHDRAWN)]
    )

    assert export._WITHDRAWN_NOTE in body
    assert "What was decided?" in body


def test_a_marked_answer_exports_its_text_and_the_note():
    body = export._render_markdown(_CONV, [_msg("assistant", "It passed.", SOURCE_STATE_DELETED)])

    assert "It passed." in body
    assert export._SOURCE_DELETED_NOTE in body
    assert export._WITHDRAWN_NOTE not in body


def test_a_normal_answer_carries_no_note():
    body = export._render_markdown(_CONV, [_msg("assistant", "It passed.")])

    assert export._SOURCE_DELETED_NOTE not in body
    assert export._WITHDRAWN_NOTE not in body


def test_the_json_export_carries_the_state():
    payload = json.loads(
        export._render_json(_CONV, [_msg("assistant", "", SOURCE_STATE_WITHDRAWN)])
    )

    assert payload["messages"][0]["source_state"] == SOURCE_STATE_WITHDRAWN
