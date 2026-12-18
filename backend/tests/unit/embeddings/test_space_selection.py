"""A tenant may pick only an allowed, catalogued, served model within the space bound (#978)."""

from __future__ import annotations

import pytest

from app.core.embedding_models import OPENSEARCH_DEFAULT_MODEL
from app.services.embeddings.registry import ServedRegistry
from app.services.embeddings.registry import ServedSpace
from app.services.embeddings.space import SpaceIdentity
from app.services.search import space_registry as sel

pytestmark = pytest.mark.unit

MINILM = "huggingface/sentence-transformers/all-MiniLM-L6-v2"
MPNET = "huggingface/sentence-transformers/all-mpnet-base-v2"


def _served(*models: tuple[str, int]) -> ServedRegistry:
    return ServedRegistry(
        [
            ServedSpace(
                SpaceIdentity(
                    model=name.removeprefix("huggingface/"),
                    revision="rev",
                    dimension=dim,
                    window_tokens=128,
                    space_type="cosinesimil",
                    tokenizer_sha256="tok",
                    dtype_class="fp32",
                ),
                ("http://tei:80",),
            )
            for name, dim in models
        ]
    )


def test_with_no_list_set_only_the_personal_model_is_offered():
    assert sel.effective_allow_list(None, OPENSEARCH_DEFAULT_MODEL) == [OPENSEARCH_DEFAULT_MODEL]


def test_the_list_is_cut_to_the_catalog_and_kept_in_catalog_order():
    allowed = sel.effective_allow_list([MPNET, "huggingface/acme/not-in-catalog", MINILM], MINILM)
    assert allowed == [MINILM, MPNET]


def test_a_served_allowed_model_is_accepted_and_names_a_new_space():
    got = sel.select_model(
        MPNET,
        allow_list=[MINILM, MPNET],
        served=_served((MINILM, 384), (MPNET, 768)),
        live_space_keys=[],
        max_spaces=3,
    )
    assert got.space_identity.model == "sentence-transformers/all-mpnet-base-v2"
    assert got.space_key.startswith("all-mpnet-base-v2-768-w128-")
    assert got.needs_new_space


def test_a_space_that_is_already_live_is_reused_even_at_the_bound():
    served = _served((MPNET, 768))
    key = served.spaces[0].space_identity.space_key()
    got = sel.select_model(
        MPNET, allow_list=[MPNET], served=served, live_space_keys=[key, "b", "c"], max_spaces=3
    )
    assert not got.needs_new_space


@pytest.mark.parametrize(
    ("model", "allow", "served", "live", "reason"),
    [
        ("huggingface/acme/nope", [MPNET], [(MPNET, 768)], [], sel.REASON_UNKNOWN_MODEL),
        (MPNET, [MINILM], [(MPNET, 768)], [], sel.REASON_NOT_ALLOWED),
        (MPNET, [MPNET], [(MINILM, 384)], [], sel.REASON_NOT_SERVED),
        (MPNET, [MPNET], [(MPNET, 768)], ["a", "b", "c"], sel.REASON_TOO_MANY_SPACES),
    ],
)
def test_refusals_carry_a_reason_and_a_fixed_sentence(model, allow, served, live, reason):
    with pytest.raises(sel.ModelSelectionRefusedError) as raised:
        sel.select_model(
            model, allow_list=allow, served=_served(*served), live_space_keys=live, max_spaces=3
        )
    assert raised.value.reason == reason
    assert str(raised.value) == sel.REFUSAL_TEXT[reason]


def test_a_server_that_runs_the_model_at_half_precision_is_not_the_fp32_space():
    half = ServedRegistry(
        [
            ServedSpace(
                SpaceIdentity(
                    "sentence-transformers/all-mpnet-base-v2",
                    "rev",
                    768,
                    128,
                    "cosinesimil",
                    "tok",
                    "fp16",
                ),
                ("http://tei:80",),
            )
        ]
    )
    with pytest.raises(sel.ModelSelectionRefusedError) as raised:
        sel.select_model(MPNET, allow_list=[MPNET], served=half, live_space_keys=[], max_spaces=3)
    assert raised.value.reason == sel.REASON_NOT_SERVED


def test_the_bound_defaults_to_the_platform_setting(monkeypatch):
    """With no explicit bound, ``SEARCH_EMBEDDING_MAX_SPACES`` decides whether a space may open."""
    from app.core.config import settings

    served = _served((MPNET, 768))
    monkeypatch.setattr(settings, "SEARCH_EMBEDDING_MAX_SPACES", 1)
    with pytest.raises(sel.ModelSelectionRefusedError) as refused:
        sel.select_model(MPNET, allow_list=[MPNET], served=served, live_space_keys=["other"])
    assert refused.value.reason == sel.REASON_TOO_MANY_SPACES

    monkeypatch.setattr(settings, "SEARCH_EMBEDDING_MAX_SPACES", 2)
    got = sel.select_model(MPNET, allow_list=[MPNET], served=served, live_space_keys=["other"])
    assert got.needs_new_space
