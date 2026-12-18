"""A conversation whose whole scope was destroyed is refused with 409, not answered empty (#1213).

Before this, a scope whose every explicit pick had been deleted resolved to ``[]`` ("match
nothing", correctly failing closed) and the turn produced an empty answer. Now the turn is
refused with ``chat_scope_unavailable`` so the UI can offer to re-choose recordings.

Only picks that are GONE for the caller qualify: no row the caller owns or is shared. A pick the
caller can still reach but that is not completed, trashed or quarantined keeps today's behaviour.
A row the caller has no relation to counts as gone, or the answer would tell anyone which uuids
exist (GH #514). A collection or tag in the scope keeps it alive too: it can gain files.
The database half (``reachable_file_count``) is replaced here; the wave suite runs it for real.
"""

from __future__ import annotations

import uuid as uuid_pkg
from types import SimpleNamespace
from typing import cast

import pytest
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError
from app.schemas.chat import ChatScope
from app.services.access.request_context import RequestContext
from app.services.chat import context_resolver as resolver

A = str(uuid_pkg.uuid4())
B = str(uuid_pkg.uuid4())
CTX = cast(RequestContext, SimpleNamespace(user=SimpleNamespace(id=1), org_id=None))
DB = cast(Session, object())


@pytest.fixture
def world(monkeypatch):
    """Nothing resolves; ``existing`` says how many picked rows still exist."""
    state: dict[str, object] = {"existing": 0, "count_calls": 0, "asked_as": None}

    def count(db, uuids, *, user_id, organization_id):
        state["count_calls"] = cast(int, state["count_calls"]) + 1
        state["asked_as"] = (user_id, organization_id)
        return state["existing"]

    monkeypatch.setattr(resolver, "_resolve_explicit_files", lambda db, ctx, uuids: set())
    monkeypatch.setattr(resolver, "_resolve_collections", lambda db, ctx, uuids: set())
    monkeypatch.setattr(resolver, "_resolve_tags", lambda db, ctx, names: set())
    monkeypatch.setattr(resolver, "reachable_file_count", count)
    return state


def test_every_pick_destroyed_is_refused_with_the_coded_409(world):
    with pytest.raises(resolver.ChatScopeUnavailableError) as raised:
        resolver.resolve_scope_file_uuids(DB, CTX, ChatScope(file_uuids=[A, B]))

    assert isinstance(raised.value, ConflictError)
    assert raised.value.status_code == 409
    detail = raised.value.detail
    assert isinstance(detail, dict)
    assert detail["code"] == "chat_scope_unavailable"


def test_a_pick_that_still_exists_keeps_the_empty_scope(world):
    """Reachable but unfinished or unavailable, not gone: the old fail-closed empty list."""
    world["existing"] = 1

    assert resolver.resolve_scope_file_uuids(DB, CTX, ChatScope(file_uuids=[A, B])) == []


@pytest.mark.parametrize(
    "extra", [{"collection_uuids": [str(uuid_pkg.uuid4())]}, {"tag_names": ["atlas"]}]
)
def test_a_collection_or_tag_keeps_the_scope_alive(world, extra):
    assert resolver.resolve_scope_file_uuids(DB, CTX, ChatScope(file_uuids=[A], **extra)) == []
    assert world["count_calls"] == 0


def test_a_speaker_filter_does_not_rescue_a_dead_scope(world):
    """Speakers narrow WITHIN recordings; with no recording left there is nothing to narrow."""
    with pytest.raises(resolver.ChatScopeUnavailableError):
        resolver.resolve_scope_file_uuids(DB, CTX, ChatScope(file_uuids=[A], speakers=["Dana"]))


def test_a_live_scope_never_asks_whether_rows_exist(world, monkeypatch):
    monkeypatch.setattr(resolver, "_resolve_explicit_files", lambda db, ctx, uuids: {A})

    assert resolver.resolve_scope_file_uuids(DB, CTX, ChatScope(file_uuids=[A, B])) == [A]
    assert world["count_calls"] == 0


def test_the_estimator_reports_zero_for_a_dead_scope_instead_of_raising(world):
    assert resolver.count_scope_files(DB, CTX, ChatScope(file_uuids=[A])) == 0


@pytest.mark.parametrize(
    ("scope", "existing", "expected"),
    [
        (ChatScope(file_uuids=[A]), 0, True),
        (ChatScope(file_uuids=[A]), 1, False),
        (ChatScope(file_uuids=[A], tag_names=["x"]), 0, False),
        (ChatScope(), 0, False),
    ],
)
def test_scope_is_unavailable_for_the_conversation_detail(world, scope, existing, expected):
    world["existing"] = existing

    assert resolver.scope_is_unavailable(DB, CTX, scope) is expected


def test_the_existence_count_is_asked_as_the_caller_in_the_callers_tenant(world):
    """The count must be scoped to the caller, or it answers for the whole deployment."""
    with pytest.raises(resolver.ChatScopeUnavailableError):
        resolver.resolve_scope_file_uuids(DB, CTX, ChatScope(file_uuids=[A]))

    assert world["asked_as"] == (CTX.user.id, CTX.org_id)
