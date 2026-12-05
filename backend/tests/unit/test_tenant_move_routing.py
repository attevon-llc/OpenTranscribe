"""Reads and writes during and after a tenant move never use the wrong space (#978 SM-C).

A move changes a tenant's ``search_tenant_space`` row twice: ``pending_space_id`` at the start, the
flip at the end. ``space_routing.resolve`` must read neither as permission to leave the source
early, and a query must never be embedded by a space's model it was not sent to.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict
from types import SimpleNamespace

import pytest

from app.services.embeddings import registry
from app.services.embeddings.space import identity_for
from app.services.embeddings.types import EmbeddingSpec
from app.services.search import space_routing
from app.services.search.space_queries import TenantSpace

pytestmark = pytest.mark.unit

MINILM = EmbeddingSpec(
    "sentence-transformers/all-MiniLM-L6-v2", None, 384, 128, "cosinesimil", "remote"
)
MPNET = EmbeddingSpec(
    "sentence-transformers/all-mpnet-base-v2", None, 768, 128, "cosinesimil", "remote"
)
MPNET_KEY = identity_for(MPNET).space_key()
MINILM_KEY = identity_for(MINILM).space_key()


class _Provider:
    server_side = False

    def __init__(self, spec: EmbeddingSpec) -> None:
        self.spec = spec


def _row(org: int, spec: EmbeddingSpec, *, pending: int | None = None, generation: int = 0):
    identity = identity_for(spec)
    block = {**asdict(spec), **identity.meta_keys()}
    return TenantSpace(org, True, 1, uuid.uuid4(), identity.space_key(), block, pending, generation)


@pytest.fixture
def world(monkeypatch):
    rows = {1: _row(1, MINILM)}
    monkeypatch.setattr(space_routing, "resolve_tenant_space", lambda org: rows.get(org))
    monkeypatch.setattr(space_routing, "original_family_identity", lambda: identity_for(MINILM))
    monkeypatch.setattr(space_routing.factory, "get_embedding_provider", lambda: _Provider(MINILM))
    monkeypatch.setattr(space_routing.factory, "provider_for_spec", lambda spec: _Provider(spec))
    monkeypatch.setattr(space_routing.settings, "SEARCH_EMBEDDING_PROVIDER", "remote")
    monkeypatch.setattr(registry, "mismatched_spaces", dict)
    return SimpleNamespace(rows=rows)


def test_a_pending_move_changes_nothing_a_reader_or_writer_sees(world):
    before = space_routing.resolve(1)
    world.rows[1] = _row(1, MINILM, pending=2)

    during = space_routing.resolve(1)

    assert (during.read_alias, during.write_alias, during.stamp) == (
        before.read_alias,
        before.write_alias,
        before.stamp,
    )
    assert during.provider is not None and during.provider.spec.dimension == 384


def test_after_the_flip_the_tenant_reads_and_embeds_in_the_target_family_only(world):
    world.rows[1] = _row(1, MPNET, generation=1)

    after = space_routing.resolve(1)

    assert after.family == MPNET_KEY and after.read_alias == f"transcript_search__{MPNET_KEY}"
    assert after.provider is not None and after.provider.spec.dimension == 768
    assert after.generation == 1


def test_a_source_model_that_stopped_being_served_mid_move_answers_keyword_only(world, monkeypatch):
    world.rows[1] = _row(1, MINILM, pending=2)
    monkeypatch.setattr(registry, "mismatched_spaces", lambda: {MINILM_KEY: "not_served"})

    handle = space_routing.resolve(1)

    assert not handle.semantic_available, "BM25 only: never the pending target's model"
    assert handle.read_alias == "transcript_search"


def test_a_flip_to_an_unserved_target_answers_keyword_only_not_with_the_old_model(
    world, monkeypatch
):
    world.rows[1] = _row(1, MPNET, generation=1)
    monkeypatch.setattr(registry, "mismatched_spaces", lambda: {MPNET_KEY: "not_served"})

    handle = space_routing.resolve(1)

    assert handle.mismatch == "not_served" and not handle.semantic_available
    assert handle.provider is not None and handle.provider.spec.dimension == 768


def test_a_target_with_the_original_models_identity_copies_into_the_original_family(world):
    block = {**asdict(MINILM), **identity_for(MINILM).meta_keys()}

    assert space_routing.target_family(1, MINILM_KEY, block) is None


def test_a_target_with_another_identity_copies_into_a_named_family(world):
    block = {**asdict(MPNET), **identity_for(MPNET).meta_keys()}

    assert space_routing.target_family(1, MPNET_KEY, block) == MPNET_KEY


def test_a_target_whose_spec_cannot_be_read_never_borrows_the_original_family(world):
    assert space_routing.target_family(1, "broken", {}) == "broken"
