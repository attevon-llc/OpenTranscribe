"""The ``chunk_derived_fields_v1`` final pipeline against a REAL OpenSearch (#1076 SQ-M).

Pending the wave run. Proves the script's behaviour (the unit test pins only the body) and that
it is the index's ``final_pipeline``, so a plain index request needs no request pipeline.
"""

from __future__ import annotations

import os
import uuid
from typing import Any

import pytest

from tests.fixtures.opensearch_test_index import create_test_index
from tests.fixtures.opensearch_test_index import delete_test_index

_OPENSEARCH_ABSENT = os.environ.get("SKIP_OPENSEARCH", "True").lower() == "true"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        _OPENSEARCH_ABSENT, reason="No OpenSearch reachable (SKIP_OPENSEARCH): needs a cluster."
    ),
]


def _doc(language: str | None, **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"file_uuid": "f", "chunk_index": 0, "content": "las canciones"}
    if language is not None:
        body["language"] = language
    return {**body, **extra}


@pytest.fixture
def indices(request: pytest.FixtureRequest):
    from app.services.opensearch_service import get_opensearch_client
    from app.services.search.index_admin import create_versioned_index
    from app.services.search.index_admin import current_target_spec
    from app.services.search.index_schema import build_versioned_index_body

    client = get_opensearch_client()
    assert client is not None

    def make(*, with_final_pipeline: bool) -> str:
        name = f"e2e-derived-{uuid.uuid4().hex[:8]}"
        # Registered before the create: a timed-out create may still have made the index.
        request.addfinalizer(lambda: delete_test_index(client, name))
        if with_final_pipeline:
            create_versioned_index(name, current_target_spec())
        else:
            from app.services.search.derived_fields import ensure_derived_fields_pipeline

            ensure_derived_fields_pipeline()
            body = build_versioned_index_body(
                current_target_spec(), created_at="2026-01-01T00:00:00"
            )
            body["settings"]["index"].pop("final_pipeline")
            create_test_index(client, name, body)
        return name

    return client, make


def _source(client: Any, index: str, doc_id: str) -> dict[str, Any]:
    client.indices.refresh(index=index)
    source: dict[str, Any] = client.get(index=index, id=doc_id)["_source"]
    return source


def test_a_document_gets_only_its_own_languages_field(indices):
    client, make = indices
    index = make(with_final_pipeline=True)
    client.index(index=index, id="es", body=_doc("es"))
    client.index(index=index, id="en", body=_doc("en"))
    client.index(index=index, id="regional", body=_doc("pt-BR"))
    client.index(index=index, id="nolang", body=_doc(None))

    es = _source(client, index, "es")
    assert es["content_es"] == "las canciones"
    assert not [k for k in es if k.startswith("content_") and k != "content_es"]
    assert not [k for k in _source(client, index, "en") if k.startswith("content_")]
    assert _source(client, index, "regional")["content_pt"] == "las canciones"
    assert not [k for k in _source(client, index, "nolang") if k.startswith("content_")]


def test_embedding_space_is_backfilled_only_when_absent(indices):
    client, make = indices
    index = make(with_final_pipeline=True)
    client.index(index=index, id="plain", body=_doc("en"))
    client.index(index=index, id="named", body=_doc("en", embedding_space="tenant-7"))
    assert _source(client, index, "plain")["embedding_space"] == "default"
    assert _source(client, index, "named")["embedding_space"] == "tenant-7"


def test_without_the_final_pipeline_nothing_is_derived(indices):
    """Red before the pipeline is attached."""
    client, make = indices
    index = make(with_final_pipeline=False)
    client.index(index=index, id="es", body=_doc("es"))
    assert "content_es" not in _source(client, index, "es")


def test_the_spanish_field_stems_a_morphological_variant(indices):
    client, make = indices
    index = make(with_final_pipeline=True)
    client.index(index=index, id="es", body=_doc("es", content="una canción bonita"))
    client.indices.refresh(index=index)
    hit = client.count(index=index, body={"query": {"match": {"content_es": "canciones"}}})
    assert hit["count"] == 1
