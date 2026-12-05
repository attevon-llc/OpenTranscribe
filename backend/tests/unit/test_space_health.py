"""The space health pass compares each live index with what is served and publishes verdicts."""

from __future__ import annotations

import dataclasses

import pytest
from opensearchpy.exceptions import ConnectionError as OpenSearchConnectionError

from app.core.config import settings
from app.services.embeddings import registry
from app.services.embeddings.space import identity_for
from app.services.embeddings.types import EmbeddingSpec
from app.services.search import chunk_index_topology as topology
from app.services.search import space_health

pytestmark = pytest.mark.unit

SPEC = EmbeddingSpec(
    "sentence-transformers/all-MiniLM-L6-v2", None, 384, 128, "cosinesimil", "opensearch"
)
SERVED = identity_for(
    dataclasses.replace(SPEC, revision="rev1", provider="remote"), tokenizer_sha256="tok"
)


def _meta(spec, **kwargs):
    return {"embedding": {**dataclasses.asdict(spec), **identity_for(spec, **kwargs).meta_keys()}}


@pytest.fixture
def plane(monkeypatch):
    monkeypatch.setattr(settings, "SEARCH_EMBEDDING_REMOTE_URLS", "http://tei:80")
    monkeypatch.setattr(
        registry,
        "discover",
        lambda urls, probe, tokenizer_sha: registry.ServedRegistry(
            [registry.ServedSpace(SERVED, tuple(urls))]
        ),
    )
    monkeypatch.setattr(space_health, "_named_families", list)
    monkeypatch.setattr(topology, "live_index", lambda client=None, space_key=None: "idx")
    state = {"meta": _meta(SPEC)}
    monkeypatch.setattr(topology, "index_meta", lambda index, client=None: state["meta"])
    registry.publish_checks([])
    yield state
    registry.publish_checks([])


def test_a_served_model_that_matches_the_index_is_ok(plane):
    [check] = space_health.run_space_checks()
    assert check.ok
    assert registry.mismatched_spaces() == {}


def test_an_index_pinned_to_another_revision_is_a_mismatch(plane):
    plane["meta"] = _meta(dataclasses.replace(SPEC, revision="other"), tokenizer_sha256="tok")
    [check] = space_health.run_space_checks()
    assert (check.ok, check.reason) == (False, "not_served")
    assert registry.mismatched_spaces() == {check.space_key: "not_served"}


def test_no_remote_url_publishes_nothing(plane, monkeypatch):
    monkeypatch.setattr(settings, "SEARCH_EMBEDDING_REMOTE_URLS", "")
    assert space_health.run_space_checks() == []


def test_an_unreadable_index_keeps_the_previous_verdicts(plane, monkeypatch):
    registry.publish_checks([registry.SpaceCheck("kept", False, "not_served")])

    def unreachable(index, client=None):
        raise OpenSearchConnectionError("N/A", "down", Exception("down"))

    monkeypatch.setattr(topology, "index_meta", unreachable)
    assert space_health.run_space_checks() == []
    assert registry.mismatched_spaces() == {"kept": "not_served"}
