"""Validating a tenant move request: every refusal is one fixed sentence (#978 SM-C, plan 10.5).

The repository reads are replaced by plain values; the model rules are the real
``space_registry.select_model`` over a real ``ServedRegistry``.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict
from types import SimpleNamespace
from typing import Any

import pytest

from app.services.embeddings.registry import ServedRegistry
from app.services.embeddings.registry import ServedSpace
from app.services.embeddings.space import identity_for
from app.services.embeddings.types import EmbeddingSpec
from app.services.search import space_admin
from app.services.search.space_admin import MoveRefusedError
from app.services.search.space_queries import TenantSpace

pytestmark = pytest.mark.unit

MINILM = EmbeddingSpec(
    "sentence-transformers/all-MiniLM-L6-v2", None, 384, 128, "cosinesimil", "remote"
)
MPNET = EmbeddingSpec(
    "sentence-transformers/all-mpnet-base-v2", None, 768, 128, "cosinesimil", "remote"
)
_DB: Any = None  # the repository reads are replaced; no session is touched
MPNET_NAME = "huggingface/sentence-transformers/all-mpnet-base-v2"
MINILM_NAME = "huggingface/sentence-transformers/all-MiniLM-L6-v2"


def _tenant(org: int | None, spec: EmbeddingSpec) -> TenantSpace:
    identity = identity_for(spec)
    block = {**asdict(spec), **identity.meta_keys()}
    return TenantSpace(org, True, 1, uuid.uuid4(), identity.space_key(), block, None, 0)


@pytest.fixture
def world(monkeypatch):
    state = SimpleNamespace(
        tenant=_tenant(5, MINILM),
        personal=_tenant(None, MINILM),
        allowed=[MPNET_NAME],
        live=[SimpleNamespace(space_key=identity_for(MINILM).space_key())],
        open_move=None,
        active_run=None,
    )
    served = ServedRegistry([ServedSpace(identity_for(MPNET), ("http://tei-b",))])
    monkeypatch.setattr(space_admin.settings, "SEARCH_EMBEDDING_PROVIDER", "remote")
    monkeypatch.setattr(
        space_admin.space_queries,
        "tenant_space",
        lambda db, org: state.personal if org is None else state.tenant,
    )
    monkeypatch.setattr(space_admin.space_queries, "allowed_models", lambda db: state.allowed)
    monkeypatch.setattr(space_admin.space_queries, "spaces_live", lambda db: state.live)
    monkeypatch.setattr(
        space_admin.tenant_move_queries, "open_move", lambda db, org: state.open_move
    )
    monkeypatch.setattr(space_admin.rebuild_run_queries, "active_run", lambda db: state.active_run)
    state.served = served
    return state


def _plan(world, org: int | None = 5, model: str = MPNET_NAME):
    return space_admin.plan_move(_DB, org, model, 9, served=world.served)


def _reason(world, **kwargs) -> str:
    with pytest.raises(MoveRefusedError) as raised:
        _plan(world, **kwargs)
    return raised.value.reason


def test_an_allowed_served_model_names_its_space(world):
    request = _plan(world)

    assert request.space_key == identity_for(MPNET).space_key()
    assert (request.organization_id, request.model_name, request.triggered_by) == (5, MPNET_NAME, 9)


def test_each_refusal_carries_its_own_fixed_sentence(world):
    world.allowed = []
    assert _reason(world) == "not_allowed"
    world.allowed = [MPNET_NAME]
    assert _reason(world, model="huggingface/not/in-the-catalog") == "unknown_model"
    assert _reason(world, model=MINILM_NAME) == "not_allowed"
    world.served = ServedRegistry([])
    assert _reason(world) == "not_served"
    with pytest.raises(MoveRefusedError) as raised:
        _plan(world)
    assert str(raised.value) == space_admin.REFUSAL_TEXT["not_served"]


def test_per_tenant_models_need_the_remote_provider(world, monkeypatch):
    monkeypatch.setattr(space_admin.settings, "SEARCH_EMBEDDING_PROVIDER", "opensearch")

    assert _reason(world) == "provider_not_remote"


def test_the_model_the_tenant_already_uses_is_refused(world):
    world.tenant = _tenant(5, MPNET)

    assert _reason(world) == "same_space"


def test_a_tenant_with_an_open_move_or_a_rebuild_in_progress_is_refused(world):
    world.open_move = object()
    assert _reason(world) == "move_open"
    world.open_move = None
    world.active_run = object()
    assert _reason(world) == "run_in_progress"


def test_a_new_space_beyond_the_platform_bound_is_refused(world, monkeypatch):
    monkeypatch.setattr(space_admin.settings, "SEARCH_EMBEDDING_MAX_SPACES", 1)

    assert _reason(world) == "too_many_spaces"


def test_the_personal_scope_is_not_limited_to_the_allow_list(world):
    world.allowed = []

    request = _plan(world, org=None)

    assert request.organization_id is None


def test_an_organization_is_limited_to_the_allow_list_and_the_personal_model(world):
    names = space_admin.allowed_models(_DB, 5)
    world.allowed = None

    assert names == [MPNET_NAME]
    assert space_admin.allowed_models(_DB, 5) == [MINILM_NAME]


def test_a_tenant_without_a_row_is_refused(world):
    world.tenant = None

    assert _reason(world) == "no_tenant_space"


def test_every_refusal_reason_has_a_sentence_and_a_wire_name():
    from typing import get_args

    from app.schemas.search_spaces import MoveRefusalReason

    assert set(space_admin.REFUSAL_TEXT) == set(get_args(MoveRefusalReason))
