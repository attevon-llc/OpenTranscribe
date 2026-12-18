"""The user chat-settings response carries the reranking value the user actually gets."""

from __future__ import annotations

import pytest

from app.api.endpoints.chat.user_settings import build_user_settings
from app.services.chat.settings import ChatSettings


def _prefs(rerank: bool | None) -> dict:
    return {
        "system_prompt": "",
        "use_context_default": True,
        "default_search_mode": "hybrid",
        "final_chunks": None,
        "rerank_enabled": rerank,
    }


@pytest.mark.parametrize(
    ("admin_on", "stored", "expected"),
    [
        (False, None, False),
        (True, None, True),
        (True, False, False),
        (False, True, False),  # a preference cannot enable what the admin disabled
        (True, True, True),
    ],
)
def test_effective_rerank_resolves_null_against_admin_ceiling(
    admin_on: bool, stored: bool | None, expected: bool
) -> None:
    admin = ChatSettings(rerank_enabled=admin_on)
    out = build_user_settings(_prefs(stored), admin)
    assert out.rerank_enabled is stored
    assert out.effective_rerank_enabled is expected
