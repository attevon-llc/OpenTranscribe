"""A tenant resolves to its own index family, provider and verdict (#978 SM-B)."""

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


class _Provider:
    server_side = False

    def __init__(self, spec: EmbeddingSpec) -> None:
        self.spec = spec


def _tenant(org: int | None, spec: EmbeddingSpec, generation: int = 0) -> TenantSpace:
    identity = identity_for(spec)
    block = {**asdict(spec), **identity.meta_keys()}
    return TenantSpace(org, True, 1, uuid.uuid4(), identity.space_key(), block, None, generation)


@pytest.fixture
def world(monkeypatch):
    """Two tenants (org 1 on MiniLM, org 2 on mpnet); the original family holds MiniLM."""
    rows = {None: _tenant(None, MINILM), 1: _tenant(1, MINILM), 2: _tenant(2, MPNET)}
    monkeypatch.setattr(space_routing, "resolve_tenant_space", lambda org: rows.get(org))
    monkeypatch.setattr(space_routing, "original_family_identity", lambda: identity_for(MINILM))
    active = _Provider(MINILM)
    monkeypatch.setattr(space_routing.factory, "get_embedding_provider", lambda: active)
    built: list[EmbeddingSpec] = []

    def provider_for_spec(spec):
        built.append(spec)
        return _Provider(spec)

    monkeypatch.setattr(space_routing.factory, "provider_for_spec", provider_for_spec)
    monkeypatch.setattr(space_routing.settings, "SEARCH_EMBEDDING_PROVIDER", "remote")
    monkeypatch.setattr(registry, "mismatched_spaces", dict)
    return SimpleNamespace(rows=rows, active=active, built=built)


def test_a_tenant_on_the_original_models_space_keeps_the_historical_aliases(world):
    handle = space_routing.resolve(1)

    assert handle.family is None
    assert handle.read_alias == "transcript_search"
    assert handle.write_alias == "transcript_chunks"
    assert handle.provider is world.active
    assert handle.stamp == "default"


def test_a_tenant_on_another_model_gets_its_own_family_and_its_own_embedder(world):
    handle = space_routing.resolve(2)

    key = identity_for(MPNET).space_key()
    assert handle.family == key
    assert handle.read_alias == f"transcript_search__{key}"
    assert handle.write_alias == f"transcript_chunks__{key}"
    assert handle.stamp == key
    assert handle.provider is not None and handle.provider.spec.model == MPNET.model
    assert handle.spec.dimension == 768


def test_two_tenants_never_share_a_read_alias_or_a_provider(world):
    one, two = space_routing.resolve(1), space_routing.resolve(2)

    assert one.read_alias != two.read_alias
    assert one.provider is not two.provider
    assert one.spec.dimension != two.spec.dimension


def test_an_organization_without_a_row_uses_the_personal_space(world):
    del world.rows[1]
    world.rows[None] = _tenant(None, MPNET)
    handle = space_routing.resolve(None)

    assert handle.family == identity_for(MPNET).space_key()


def test_no_tenant_rows_at_all_routes_to_the_original_family(world, monkeypatch):
    monkeypatch.setattr(space_routing, "resolve_tenant_space", lambda org: None)

    handle = space_routing.resolve(9)

    assert handle.family is None and handle.provider is world.active
    assert handle.read_alias == "transcript_search"


def test_a_failed_served_model_check_disables_that_space_only(world, monkeypatch):
    bad = identity_for(MPNET).space_key()
    monkeypatch.setattr(registry, "mismatched_spaces", lambda: {bad: "not_served"})

    broken, healthy = space_routing.resolve(2), space_routing.resolve(1)

    assert broken.mismatch == "not_served" and not broken.semantic_available
    assert healthy.mismatch is None and healthy.semantic_available


def test_the_original_family_mismatch_is_read_under_its_recorded_key(world, monkeypatch):
    key = identity_for(MINILM).space_key()
    monkeypatch.setattr(registry, "mismatched_spaces", lambda: {key: "not_served"})

    assert not space_routing.resolve(1).semantic_available


def test_a_named_space_without_a_remote_provider_answers_keyword_only(world, monkeypatch):
    monkeypatch.setattr(space_routing.settings, "SEARCH_EMBEDDING_PROVIDER", "opensearch")

    handle = space_routing.resolve(2)

    assert handle.provider is None and not handle.semantic_available
    assert world.built == []


def test_a_spec_that_cannot_be_read_never_borrows_another_spaces_model(world):
    world.rows[2] = TenantSpace(2, True, 5, uuid.uuid4(), "broken-space", {}, None, 3)

    handle = space_routing.resolve(2)

    assert handle.provider is None and handle.mismatch == space_routing.REASON_NO_SPEC
    assert handle.read_alias == "transcript_search__broken-space"


def test_a_pinned_original_index_still_matches_the_unpinned_seed(world, monkeypatch):
    pinned = identity_for(MINILM, tokenizer_sha256="ab" * 32)
    monkeypatch.setattr(space_routing, "original_family_identity", lambda: pinned)

    assert space_routing.resolve(1).family is None


def test_a_flip_during_a_read_reruns_it_once(world):
    calls: list[int] = []

    @space_routing.retried_across_flip
    def read(*, organization_id: int | None) -> str:
        calls.append(world.rows[organization_id].generation)
        if len(calls) == 1:
            world.rows[organization_id] = _tenant(organization_id, MPNET, generation=1)
        return "answer"

    assert read(organization_id=1) == "answer"
    assert calls == [0, 1]


def test_no_flip_runs_the_read_once(world):
    calls: list[int] = []

    @space_routing.retried_across_flip
    def read(organization_id: int | None) -> None:
        calls.append(1)

    read(2)
    assert calls == [1]
