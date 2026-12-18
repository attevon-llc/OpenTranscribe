"""The caller's hidden files are left out of the retrieval QUERY, not out of its answer (audit D10).

Chat used to retrieve a candidate pool, drop the hidden files' chunks afterwards and so reason
over fewer excerpts than asked for, while search excluded them in the query. The exclusion is
now a ``must_not`` clause of the chunk and digest queries, and it is part of the cache key of a
cached retrieval so a hide is never answered from a pool that still holds the file.
"""

from __future__ import annotations

import json
from contextlib import nullcontext
from typing import Any

import pytest

from app.services.chat import fanout as chat_fanout
from app.services.chat import planner
from app.services.chat import retrieval
from app.services.chat import retrieval_cache
from app.services.chat.router import INTENT_LOOKUP
from app.services.chat.router import TIER_CHUNK
from app.services.chat.router import Route
from app.services.chat.settings import ChatSettings
from app.services.search import chunk_retrieval
from app.services.search import hybrid_search_service as hss
from app.services.search import search_infra
from tests.fixtures import state_resets
from tests.fixtures.space_handles import original_space

pytestmark = pytest.mark.unit

HIDDEN = ["11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"]
MUST_NOT = {"bool": {"must_not": {"terms": {"file_uuid": HIDDEN}}}}


class _Recorder:
    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []

    def search(self, index=None, body=None, params=None) -> dict[str, Any]:
        self.bodies.append(body or {})
        return {"hits": {"hits": [], "total": {"value": 0}}}


@pytest.fixture
def recorder(monkeypatch) -> _Recorder:
    rec = _Recorder()
    monkeypatch.setattr(chunk_retrieval, "get_opensearch_client", lambda: rec)
    monkeypatch.setattr(chunk_retrieval, "resolve", lambda organization_id: original_space())
    monkeypatch.setattr(
        hss.HybridSearchService,
        "_generate_query_embedding",
        lambda self, query, mode, space: (None, False, False),
    )
    monkeypatch.setattr(search_infra, "ensure_search_pipeline_exists", lambda fusion=None: True)
    return rec


def _clauses(body: dict[str, Any]) -> str:
    return json.dumps(body, sort_keys=True)


def test_the_chunk_query_excludes_the_hidden_files(recorder):
    chunk_retrieval.retrieve_chunks(
        "budget", user_id=7, search_mode="keyword", exclude_file_uuids=HIDDEN
    )

    assert json.dumps(MUST_NOT, sort_keys=True)[1:-1] in _clauses(recorder.bodies[0])


def test_the_digest_query_excludes_the_hidden_files(recorder):
    chunk_retrieval.retrieve_digests(
        "budget", user_id=7, search_mode="keyword", exclude_file_uuids=HIDDEN
    )

    assert json.dumps(MUST_NOT, sort_keys=True)[1:-1] in _clauses(recorder.bodies[0])


def test_a_query_without_a_hide_has_no_exclusion(recorder):
    chunk_retrieval.retrieve_chunks("budget", user_id=7, search_mode="keyword")

    assert '"terms": {"file_uuid"' not in _clauses(recorder.bodies[0])


def test_the_scope_hash_changes_with_the_hidden_set_and_not_without_one():
    plain = retrieval_cache.scope_hash(None)

    assert retrieval_cache.scope_hash(None, exclude_file_uuids=[]) == plain
    assert retrieval_cache.scope_hash(None, exclude_file_uuids=HIDDEN) != plain
    assert retrieval_cache.scope_hash(
        None, exclude_file_uuids=HIDDEN
    ) == retrieval_cache.scope_hash(None, exclude_file_uuids=list(reversed(HIDDEN)))


@pytest.fixture
def cold_retrieval(monkeypatch) -> None:
    """``retrieve_context`` with no cache hit and no database behind the space lookup."""
    monkeypatch.setattr(retrieval, "resolve", lambda organization_id: original_space())
    monkeypatch.setattr(retrieval_cache, "get_cached", lambda key: None)
    monkeypatch.setattr(retrieval_cache, "set_cached", lambda *a, **k: None)


def test_retrieve_context_hands_the_exclusion_to_both_legs(monkeypatch, cold_retrieval):
    seen: dict[str, Any] = {}

    def fake_chunks(query, **kwargs):
        seen["chunks"] = kwargs.get("exclude_file_uuids")
        return []

    def fake_digests(query, **kwargs):
        seen["digests"] = kwargs.get("exclude_file_uuids")
        return []

    monkeypatch.setattr(retrieval, "retrieve_chunks", fake_chunks)
    monkeypatch.setattr(chunk_retrieval, "retrieve_digests", fake_digests)

    retrieval.retrieve_context(
        query="budget",
        user_id=7,
        organization_id=None,
        file_uuids=None,
        settings=ChatSettings(rerank_enabled=False, semantic_cache_enabled=False),
        wants_digest=True,
        exclude_file_uuids=HIDDEN,
    )

    assert seen == {"chunks": HIDDEN, "digests": HIDDEN}


def test_every_fanout_leg_excludes_the_hidden_files(monkeypatch):
    state_resets.reset_chat_leg_executor()
    seen: list[Any] = []

    def fake_chunks(query, **kwargs):
        seen.append(kwargs.get("exclude_file_uuids"))
        return []

    monkeypatch.setattr(chunk_retrieval, "retrieve_chunks", fake_chunks)

    chat_fanout._run_plan_fanout(
        plan=planner.Plan(subquestions=("sub one",)),
        decision=Route(intent=INTENT_LOOKUP, tiers=(TIER_CHUNK,)),
        effective_query="the question",
        question="the question",
        user_id=1,
        organization_id=None,
        file_uuids=None,
        speakers=None,
        settings=ChatSettings(),
        search_mode="hybrid",
        session_scope=lambda: nullcontext(),
        assistant_message_uuid="00000000-0000-0000-0000-000000000000",
        meta={},
        exclude_file_uuids=HIDDEN,
    )
    state_resets.reset_chat_leg_executor()

    assert seen == [HIDDEN, HIDDEN]
