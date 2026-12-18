"""The space key and fingerprint name exactly what makes two vectors comparable (#978 SM-A)."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from app.services.embeddings.space import DTYPE_FP16
from app.services.embeddings.space import SpaceIdentity
from app.services.embeddings.space import dtype_class_of
from app.services.embeddings.space import identity_for
from app.services.embeddings.space import identity_from_meta
from app.services.embeddings.space import model_slug
from app.services.embeddings.types import EmbeddingSpec
from tests.unit.support._migration_detection import load_revision_module

pytestmark = pytest.mark.unit

SPEC = EmbeddingSpec(
    model="sentence-transformers/all-MiniLM-L6-v2",
    revision="abc123",
    dimension=384,
    window_tokens=128,
    space_type="cosinesimil",
    provider="remote",
)


def test_the_same_spec_gives_the_same_key_and_fingerprint():
    a, b = identity_for(SPEC, tokenizer_sha256="t1"), identity_for(SPEC, tokenizer_sha256="t1")
    assert a.space_key() == b.space_key()
    assert a.fingerprint() == b.fingerprint()


@pytest.mark.parametrize(
    "change",
    [
        {"revision": "def456"},
        {"window_tokens": 256},
        {"dimension": 768},
        {"model": "sentence-transformers/all-mpnet-base-v2"},
    ],
)
def test_a_change_to_the_spec_changes_the_key(change):
    base = identity_for(SPEC, tokenizer_sha256="t1")
    other = identity_for(dataclasses.replace(SPEC, **change), tokenizer_sha256="t1")
    assert other.space_key() != base.space_key()
    assert other.fingerprint() != base.fingerprint()


def test_a_change_to_the_tokenizer_or_dtype_class_changes_the_key():
    base = identity_for(SPEC, tokenizer_sha256="t1")
    assert identity_for(SPEC, tokenizer_sha256="t2").space_key() != base.space_key()
    assert identity_for(SPEC, tokenizer_sha256="t1", dtype_class=DTYPE_FP16).space_key() != (
        base.space_key()
    )


def test_the_provider_is_not_part_of_the_space():
    """opensearch and remote make the same vectors (the parity gate); switching is no new space."""
    remote = identity_for(SPEC)
    inside = identity_for(dataclasses.replace(SPEC, provider="opensearch"))
    assert remote.space_key() == inside.space_key()


def test_the_key_shape_is_alias_safe():
    key = identity_for(SPEC).space_key()
    assert key.startswith("all-minilm-l6-v2-384-w128-")
    assert len(key.rsplit("-", 1)[1]) == 8
    assert key == key.lower()
    assert set(key) <= set("abcdefghijklmnopqrstuvwxyz0123456789-")


def test_slug_is_bounded_and_never_empty():
    assert len(model_slug("org/" + "x" * 200)) <= 40
    assert model_slug("///") == "model"
    assert model_slug("a/Some_Model.v2") == "some-model-v2"


def test_an_unknown_dtype_class_is_refused():
    with pytest.raises(ValueError, match="dtype_class"):
        identity_for(SPEC, dtype_class="int8")


@pytest.mark.parametrize(
    ("served", "expected"),
    [("float16", "fp16"), ("float32", "fp32"), (None, "fp32"), ("bfloat16", "fp16")],
)
def test_server_dtype_maps_to_a_class(served, expected):
    assert dtype_class_of(served) == expected


def test_an_unpinned_index_matches_any_revision_but_a_pinned_one_does_not():
    served = identity_for(SPEC, tokenizer_sha256="t1")
    unpinned = identity_for(dataclasses.replace(SPEC, revision=None))
    assert unpinned.matches(served)
    pinned = identity_for(SPEC, tokenizer_sha256="t1")
    assert pinned.matches(served)
    assert not pinned.matches(dataclasses.replace(served, revision="other"))
    assert not pinned.matches(dataclasses.replace(served, revision=None))
    assert not pinned.matches(dataclasses.replace(served, tokenizer_sha256="t2"))


@pytest.mark.parametrize(
    "field", ["model", "dimension", "window_tokens", "space_type", "dtype_class"]
)
def test_the_fields_every_index_pins_must_always_match(field):
    index = identity_for(dataclasses.replace(SPEC, revision=None))
    value = getattr(index, field)
    wrong = value + 1 if isinstance(value, int) else f"{value}-x"
    changed: dict[str, Any] = {field: wrong}
    assert not index.matches(dataclasses.replace(index, **changed))


def test_the_meta_block_round_trips_and_an_old_block_reads_as_unpinned():
    identity = identity_for(SPEC, tokenizer_sha256="t1", dtype_class=DTYPE_FP16)
    meta = {"embedding": {**dataclasses.asdict(SPEC), **identity.meta_keys()}}
    assert identity_from_meta(meta) == identity
    old = {"embedding": dataclasses.asdict(SPEC)}
    assert identity_from_meta(old) == identity_for(SPEC)
    assert identity_from_meta({}) is None
    assert identity_from_meta({"embedding": {"model": "x"}}) is None


def test_the_migration_seed_is_the_same_key_the_application_computes():
    module = load_revision_module("v476_add_search_embedding_spaces")
    key, spec = module.seed_space(None, None)
    expected = SpaceIdentity(
        model="sentence-transformers/all-MiniLM-L6-v2",
        revision=None,
        dimension=384,
        window_tokens=128,
        space_type="cosinesimil",
        tokenizer_sha256=None,
        dtype_class="fp32",
    )
    assert key == expected.space_key()
    assert spec["fingerprint"] == expected.fingerprint()
    assert {
        k: spec[k] for k in ("space_key", "fingerprint", "tokenizer_sha256", "dtype_class")
    } == (expected.meta_keys())
    short_key, _ = module.seed_space("all-mpnet-base-v2", "768")
    assert short_key.startswith("all-mpnet-base-v2-768-w128-")
