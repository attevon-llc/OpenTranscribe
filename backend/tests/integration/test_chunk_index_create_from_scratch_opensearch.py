"""A fresh stack can create the chunk index, with its synonym analyzer (#1076 SQ-L).

The first wave-2 gate on a fresh stack (``otfresh-v080w2``) could not create any chunk index:
OpenSearch answered ``400 Failed to build analyzers: [syn_search]`` because the synonym rule
file the analyzer names had never been written, so nothing was indexed and a later bulk write
auto-created a dynamically mapped ``transcript_chunks``. Unit tests could not see it: they never
ask a real node to build the analyzer. These two ask the stack under test:

* the stack provisions the rule file: an index that declares ONLY the synonym analyzer is
  accepted. A red here means a deployment path no longer writes the file (the backend does it
  at startup, ``main.py``), which leaves a fresh install without synonyms;
* creating the chunk index from scratch through the app's own path never fails, whatever the
  file's state (``index_admin.create_versioned_index`` drops the analyzer it cannot build).
"""

from __future__ import annotations

import os
import uuid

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


@pytest.fixture
def client():
    from app.services.opensearch_service import get_opensearch_client

    found = get_opensearch_client()
    assert found is not None, "SKIP_OPENSEARCH said a cluster was reachable but it is not"
    return found


def _name(kind: str) -> str:
    return f"test_chunk_create_{kind}_{uuid.uuid4().hex[:10]}"


def test_the_stack_provisions_the_synonym_rule_file(client):
    from app.services.search import synonym_analysis

    if not synonym_analysis.synonyms_supported():
        pytest.fail("this stack is a managed domain (sigv4); the gate targets a compose stack")
    name = _name("syn")
    body = {
        "settings": {
            "index": {"number_of_replicas": 0},
            "analysis": synonym_analysis.synonym_analysis(),
        },
        "mappings": {
            "properties": {
                "content": {"type": "text", "fields": {"syn": synonym_analysis.content_syn_field()}}
            }
        },
    }
    try:
        create_test_index(client, name, body)
        analyzers = client.indices.get_settings(index=name)[name]["settings"]["index"]["analysis"]
        assert synonym_analysis.SYNONYM_SEARCH_ANALYZER in analyzers["analyzer"]
    finally:
        delete_test_index(client, name)


def test_the_chunk_index_is_created_from_scratch_through_the_app_path(client):
    from app.services.embeddings.types import EmbeddingSpec
    from app.services.search.index_admin import create_versioned_index

    # The body is the subject, not the model: an app-side spec needs no deployed model or DB.
    spec = EmbeddingSpec("test-model", None, 384, 128, "cosinesimil", "remote")
    name = _name("plane")
    try:
        create_versioned_index(name, spec, building=True)
        index = client.indices.get(index=name)[name]
        syn = index["mappings"]["properties"]["content"]["fields"]["syn"]
        analyzers = index["settings"]["index"]["analysis"]["analyzer"]
        # Whatever the file's state, the mapping only names an analyzer the index really has.
        if "search_analyzer" in syn:
            assert syn["search_analyzer"] in analyzers
        assert index["mappings"]["properties"]["file_uuid"]["type"] == "keyword"
        assert index["mappings"]["properties"]["doc_type"]["type"] == "keyword"
    finally:
        delete_test_index(client, name)
