"""Creating the chunk index never fails because the synonym rule file is absent (#1076 SQ-L).

OpenSearch refuses ``PUT <index>`` with ``400 illegal_argument_exception: Failed to build
analyzers: [syn_search]`` when the ``synonym_graph`` filter's ``synonyms_path`` names a file the
node cannot read (``synonyms_path`` is relative to each node's ``config`` directory:
https://docs.opensearch.org/latest/im-plugin/refresh-analyzer/). The first wave-2 gate on a
fresh stack hit exactly that: the chunk index is created lazily by whichever process indexes
first, a Celery worker has no ``/search-synonyms`` mount, so nobody had written the file, every
create failed, and a later bulk write to the alias auto-created a dynamically mapped
``transcript_chunks`` that broke every keyword aggregation and sort after it.

Synonyms are an optional recall boost; the transcript index is not. So a create the synonym
analyzer cannot build is retried WITHOUT it, and the synonym admin API then reports the index
as needing its rebuild (``synonyms.KEY_NEEDS_REBUILD``), which is the truth.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from opensearchpy.exceptions import RequestError

from app.services.embeddings.types import EmbeddingSpec
from app.services.search import index_admin
from app.services.search import synonym_analysis

_SPEC = EmbeddingSpec("m", None, 384, 128, "cosinesimil", "remote")
_REASON = f"Failed to build analyzers: [{synonym_analysis.SYNONYM_SEARCH_ANALYZER}]"
# The response body OpenSearch 3.x returns for the create (as logged by the wave-2 gate).
_BUILD_FAILURE = RequestError(
    400,
    "illegal_argument_exception",
    {
        "error": {
            "root_cause": [{"type": "illegal_argument_exception", "reason": _REASON}],
            "type": "illegal_argument_exception",
            "reason": _REASON,
        },
        "status": 400,
    },
)


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    fake = MagicMock()
    monkeypatch.setattr(index_admin, "ensure_derived_fields_pipeline", lambda: None)
    monkeypatch.setattr(index_admin, "ensure_synonym_file", lambda: None)
    monkeypatch.setattr(index_admin._client, "opensearch_client", fake)
    return fake


def _bodies(client: MagicMock) -> list[dict[str, Any]]:
    return [call.kwargs["body"] for call in client.indices.create.call_args_list]


def test_an_unbuildable_synonym_analyzer_creates_the_index_without_it(client):
    client.indices.create.side_effect = [_BUILD_FAILURE, {"acknowledged": True}]

    index_admin.create_versioned_index("transcript_chunks_v6_0001", _SPEC)

    first, second = _bodies(client)
    assert synonym_analysis.SYNONYM_SEARCH_ANALYZER in first["settings"]["analysis"]["analyzer"]
    analysis = second["settings"]["analysis"]
    assert synonym_analysis.SYNONYM_SEARCH_ANALYZER not in analysis["analyzer"]
    assert synonym_analysis.SYNONYM_FILTER not in analysis["filter"]
    syn = second["mappings"]["properties"]["content"]["fields"]["syn"]
    # The sub-field stays, so a query naming content.syn still runs (standard, no synonyms).
    assert syn == {"type": "text", "analyzer": "standard"}
    # Everything else in the body is untouched: only the synonym bundle is dropped.
    assert "trigram" in analysis["analyzer"]
    assert second["mappings"]["_meta"] == first["mappings"]["_meta"]


def test_a_buildable_index_is_created_once_with_the_synonym_analyzer(client):
    index_admin.create_versioned_index("transcript_chunks_v6_0001", _SPEC)

    (body,) = _bodies(client)
    assert synonym_analysis.SYNONYM_SEARCH_ANALYZER in body["settings"]["analysis"]["analyzer"]


@pytest.mark.parametrize(
    "error",
    [
        RequestError(400, "resource_already_exists_exception", "index already exists"),
        RequestError(400, "illegal_argument_exception", "Failed to build analyzers: [trigram]"),
    ],
)
def test_any_other_create_failure_still_raises_unchanged(client, error):
    client.indices.create.side_effect = error

    with pytest.raises(RequestError) as raised:
        index_admin.create_versioned_index("transcript_chunks_v6_0001", _SPEC)

    assert raised.value is error
    assert client.indices.create.call_count == 1


def test_stripping_the_synonym_bundle_does_not_mutate_the_shared_body():
    from app.services.search.index_schema import TRANSCRIPT_CHUNKS_INDEX_BODY

    stripped = synonym_analysis.without_synonym_analyzer(TRANSCRIPT_CHUNKS_INDEX_BODY)

    assert (
        synonym_analysis.SYNONYM_SEARCH_ANALYZER not in stripped["settings"]["analysis"]["analyzer"]
    )
    analyzers = TRANSCRIPT_CHUNKS_INDEX_BODY["settings"]["analysis"]["analyzer"]
    assert synonym_analysis.SYNONYM_SEARCH_ANALYZER in analyzers
