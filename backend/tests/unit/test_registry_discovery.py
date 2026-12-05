"""Discovery builds ``fingerprint -> urls``; a mismatch turns one space's semantic leg off."""

from __future__ import annotations

from typing import Any

import pytest
from prometheus_client import REGISTRY

from app.services.embeddings import registry
from app.services.embeddings.space import SpaceIdentity
from app.services.embeddings.space import identity_for
from app.services.embeddings.types import EmbeddingSpec

pytestmark = pytest.mark.unit

MINILM = "sentence-transformers/all-MiniLM-L6-v2"
MPNET = "sentence-transformers/all-mpnet-base-v2"


class FakeProbe:
    def __init__(
        self, answers: dict[tuple[str, str], dict[str, Any]], dims: dict[str, int] | None = None
    ):
        self.answers = answers
        self.dims = dims or {}
        self.dimension_calls: list[tuple[str, str]] = []

    def get_json(self, url: str, path: str):
        return self.answers.get((url, path))

    def embed_dimension(self, url: str, model: str):
        self.dimension_calls.append((url, model))
        return self.dims.get(model)


def _sha(model: str, revision: str | None) -> str | None:
    return f"tok-{model.rsplit('/', 1)[-1]}"


def _tei(model: str, sha: str = "rev1", dtype: str = "float32") -> dict[str, Any]:
    return {"model_id": model, "model_sha": sha, "model_dtype": dtype}


def test_a_multi_model_server_and_a_tei_server_build_fingerprint_to_urls():
    probe = FakeProbe(
        {
            ("http://engine:8080", "/v1/models"): {
                "data": [
                    {
                        "id": MINILM,
                        "revision": "rev1",
                        "dimension": 384,
                        "dtype": "float32",
                        "window_tokens": 128,
                        "tokenizer_sha256": "tok-all-MiniLM-L6-v2",
                    },
                    {
                        "id": MPNET,
                        "revision": "rev2",
                        "dimension": 768,
                        "dtype": "float32",
                        "window_tokens": 128,
                        "tokenizer_sha256": "tok-all-mpnet-base-v2",
                    },
                ]
            },
            ("http://tei-b:80", "/info"): _tei("sentence-transformers/all-distilroberta-v1"),
        }
    )
    reg = registry.discover(
        ["http://engine:8080", "http://tei-b:80"], probe=probe, tokenizer_sha=_sha
    )
    models = {s.space_identity.model: s for s in reg.spaces}
    assert set(models) == {MINILM, MPNET, "sentence-transformers/all-distilroberta-v1"}
    assert models[MPNET].space_identity.dimension == 768
    assert models[MPNET].urls == ("http://engine:8080",)
    # TEI /info has no dimension: it comes from the catalog, not a probe.
    assert models["sentence-transformers/all-distilroberta-v1"].space_identity.dimension == 768
    assert probe.dimension_calls == []


def test_two_urls_with_one_fingerprint_are_replicas_used_round_robin():
    probe = FakeProbe(
        {("http://a:80", "/info"): _tei(MINILM), ("http://b:80", "/info"): _tei(MINILM)}
    )
    reg = registry.discover(["http://a:80", "http://b:80"], probe=probe, tokenizer_sha=_sha)
    [served] = reg.spaces
    assert served.urls == ("http://a:80", "http://b:80")
    fp = served.space_identity.fingerprint()
    assert [reg.pick_url(fp) for _ in range(4)] == ["http://a:80", "http://b:80"] * 2
    assert reg.pick_url("unknown") is None


def test_same_model_at_a_different_revision_is_a_different_fingerprint():
    probe = FakeProbe(
        {
            ("http://a:80", "/info"): _tei(MINILM, "rev1"),
            ("http://b:80", "/info"): _tei(MINILM, "rev2"),
        }
    )
    reg = registry.discover(["http://a:80", "http://b:80"], probe=probe, tokenizer_sha=_sha)
    assert len(reg.spaces) == 2


def test_an_unreachable_url_is_left_out_and_an_unknown_model_is_probed_for_its_dimension():
    probe = FakeProbe(
        {("http://tei:80", "/info"): _tei("acme/custom-embedder")},
        dims={"acme/custom-embedder": 1024},
    )
    reg = registry.discover(["http://down:80", "http://tei:80"], probe=probe, tokenizer_sha=_sha)
    [served] = reg.spaces
    assert served.space_identity.dimension == 1024
    assert probe.dimension_calls == [("http://tei:80", "acme/custom-embedder")]
    assert (
        registry.discover(
            ["http://tei:80"],
            probe=FakeProbe({("http://tei:80", "/info"): _tei("acme/x")}),
            tokenizer_sha=_sha,
        ).spaces
        == []
    ), "a model whose dimension cannot be resolved is not served"


def _identity(revision: str | None = "rev1") -> SpaceIdentity:
    return identity_for(
        EmbeddingSpec(MINILM, revision, 384, 128, "cosinesimil", "remote"),
        tokenizer_sha256="tok-all-MiniLM-L6-v2",
    )


def _served(identity: SpaceIdentity) -> registry.ServedRegistry:
    return registry.ServedRegistry([registry.ServedSpace(identity, ("http://a:80",))])


def test_a_matching_server_passes_and_a_changed_revision_fails_the_check():
    index = _identity("rev1")
    assert registry.check_space("k", index, _served(_identity("rev1"))).ok
    changed = registry.check_space("k", index, _served(_identity("rev2")))
    assert (changed.ok, changed.reason) == (False, "not_served")
    assert registry.check_space("k", None, _served(index)).reason == "no_identity"


def _gauge(space: str) -> float | None:
    return REGISTRY.get_sample_value("search_embedding_space_mismatch", {"space": space})


def test_a_failed_check_marks_only_that_space_and_sets_the_gauge():
    registry.publish_checks(
        [
            registry.SpaceCheck("space-a", False, "not_served"),
            registry.SpaceCheck("space-b", True, "ok"),
        ]
    )
    assert registry.mismatched_spaces() == {"space-a": "not_served"}
    assert _gauge("space-a") == 1.0
    assert _gauge("space-b") == 0.0
    registry.publish_checks([registry.SpaceCheck("space-a", True, "ok")])
    assert registry.mismatched_spaces() == {}
    assert _gauge("space-a") == 0.0


def test_a_space_that_disappears_between_passes_clears_its_alert():
    registry.publish_checks([registry.SpaceCheck("space-gone", False, "not_served")])
    assert _gauge("space-gone") == 1.0
    registry.publish_checks([])
    assert registry.mismatched_spaces() == {}
    assert _gauge("space-gone") == 0.0
