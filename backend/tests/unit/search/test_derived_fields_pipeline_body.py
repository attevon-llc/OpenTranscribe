"""``chunk_derived_fields_v1``: one script processor, one language constant, drift healed.

The script itself runs inside OpenSearch (``test_derived_fields_opensearch.py``, pending the
wave run); here the pipeline BODY is pinned so the Python side cannot drift from it.
"""

from __future__ import annotations

import copy
from typing import Any
from unittest.mock import MagicMock

import pytest
from opensearchpy.exceptions import NotFoundError

from app.services.search import derived_fields as df
from app.services.search.embedding_space import DEFAULT_EMBEDDING_SPACE
from app.services.search.language_fields import SEARCH_LANGUAGE_FIELDS


def test_the_body_is_a_single_painless_script_processor():
    body = df.derived_fields_pipeline_body()
    assert len(body["processors"]) == 1
    script = body["processors"][0]["script"]
    assert script["lang"] == "painless"
    assert script["source"].strip()


def test_the_language_set_in_the_script_params_is_the_one_constant():
    params = df.derived_fields_pipeline_body()["processors"][0]["script"]["params"]
    assert params["languages"] == list(SEARCH_LANGUAGE_FIELDS)
    assert params["default_space"] == DEFAULT_EMBEDDING_SPACE


def test_the_script_has_no_language_list_of_its_own():
    """A literal list in the script would be a second copy of the bounded set."""
    source = df.derived_fields_pipeline_body()["processors"][0]["script"]["source"]
    assert "params['languages']" in source
    assert not any(
        f"'{lang}'" in source or f'"{lang}"' in source for lang in SEARCH_LANGUAGE_FIELDS
    )


class _FakeIngest:
    """An in-memory ingest API: what ``put_pipeline`` stores is what ``get_pipeline`` returns."""

    def __init__(self, stored: dict[str, Any] | None) -> None:
        self.pipelines: dict[str, Any] = (
            {} if stored is None else {df.DERIVED_FIELDS_PIPELINE_ID: stored}
        )
        self.puts = 0

    # The client's keyword is ``id``; **named keeps this fake from shadowing the builtin.
    def get_pipeline(self, **named: str) -> dict[str, Any]:
        name = named["id"]
        if name not in self.pipelines:
            raise NotFoundError(404, "not_found", {})
        return {name: self.pipelines[name]}

    def put_pipeline(self, **named: Any) -> None:
        self.puts += 1
        self.pipelines[named["id"]] = named["body"]


@pytest.fixture
def install(monkeypatch: pytest.MonkeyPatch):
    def _install(stored: dict[str, Any] | None) -> _FakeIngest:
        ingest = _FakeIngest(stored)
        monkeypatch.setattr(df._client, "opensearch_client", MagicMock(ingest=ingest))
        return ingest

    return _install


def test_a_missing_pipeline_is_created(install):
    ingest = install(None)
    df.ensure_derived_fields_pipeline()
    assert ingest.pipelines == {df.DERIVED_FIELDS_PIPELINE_ID: df.derived_fields_pipeline_body()}


def test_a_matching_pipeline_is_left_alone(install):
    ingest = install(df.derived_fields_pipeline_body())
    df.ensure_derived_fields_pipeline()
    assert ingest.puts == 0
    assert df.pipeline_matches(
        ingest.pipelines[df.DERIVED_FIELDS_PIPELINE_ID], df.derived_fields_pipeline_body()
    )


@pytest.mark.parametrize("field", ["source", "params", "lang"])
def test_a_drifted_script_is_replaced(install, field: str):
    drifted = copy.deepcopy(df.derived_fields_pipeline_body())
    drifted["processors"][0]["script"][field] = "changed"
    ingest = install(drifted)
    df.ensure_derived_fields_pipeline()
    assert ingest.pipelines[df.DERIVED_FIELDS_PIPELINE_ID] == df.derived_fields_pipeline_body()


def test_an_extra_processor_is_drift(install):
    drifted = copy.deepcopy(df.derived_fields_pipeline_body())
    drifted["processors"].append({"set": {"field": "x", "value": 1}})
    ingest = install(drifted)
    df.ensure_derived_fields_pipeline()
    assert len(ingest.pipelines[df.DERIVED_FIELDS_PIPELINE_ID]["processors"]) == 1


def test_every_index_creation_ensures_the_pipeline_first(monkeypatch: pytest.MonkeyPatch):
    from app.services.embeddings.types import EmbeddingSpec
    from app.services.search import index_admin

    order: list[str] = []
    client = MagicMock()
    client.indices.create.side_effect = lambda **_: order.append("create")
    monkeypatch.setattr(index_admin, "ensure_derived_fields_pipeline", lambda: order.append("pipe"))
    monkeypatch.setattr(index_admin._client, "opensearch_client", client)
    spec = EmbeddingSpec("m", None, 384, 128, "cosinesimil", "remote")
    index_admin.create_versioned_index("transcript_chunks_v6_0002", spec)
    assert order == ["pipe", "create"]
