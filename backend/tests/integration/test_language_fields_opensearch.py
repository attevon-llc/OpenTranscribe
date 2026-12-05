"""``content_<lang>`` against a REAL OpenSearch (#1076 SQ-L).

A Spanish morphological variant ("luces" for "luz") is found through ``content_es`` and NOT
through the English-analysed ``content`` alone: red before the language field is added to the
query's field list.

The pair must be one the English field cannot bridge. An earlier version used "canciones" for
"canción" and failed: the English analyser stems the query to ``cancion``, one edit from the
document's ``canción``, and a single-word query is fuzzy (``fuzziness: AUTO``), so ``content``
alone already matched. "luces" stems to ``luce`` in English, two edits from ``luz`` (AUTO allows
one at that length), while ``light_spanish`` folds it to ``luz`` (``_analyze``, measured).
"""

from __future__ import annotations

import os
import uuid

import pytest

from tests.fixtures.opensearch_test_index import delete_test_index

_OPENSEARCH_ABSENT = os.environ.get("SKIP_OPENSEARCH", "True").lower() == "true"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        _OPENSEARCH_ABSENT, reason="No OpenSearch reachable (SKIP_OPENSEARCH): needs a cluster."
    ),
]


@pytest.fixture
def index():
    from app.services.opensearch_service import get_opensearch_client
    from app.services.search.index_admin import create_versioned_index
    from app.services.search.index_admin import current_target_spec

    client = get_opensearch_client()
    assert client is not None
    name = f"e2e-langfields-{uuid.uuid4().hex[:8]}"
    try:
        create_versioned_index(name, current_target_spec())
        client.index(
            index=name,
            id="es",
            body={
                "file_uuid": "es",
                "chunk_index": 0,
                "language": "es",
                "content": "una luz bonita",
            },
        )
        client.index(
            index=name,
            id="en",
            body={
                "file_uuid": "en",
                "chunk_index": 0,
                "language": "en",
                "content": "a pretty song",
            },
        )
        client.indices.refresh(index=name)
        yield client, name
    finally:
        delete_test_index(client, name)


def _count(client, name, query, options):
    from app.services.search.hybrid_search_service import HybridSearchService

    fields = HybridSearchService._get_search_fields(False, use_exact=False, options=options)
    clause = HybridSearchService._build_text_query(query, fields)
    return client.count(index=name, body={"query": clause})["count"]


def test_a_spanish_variant_needs_the_spanish_field(index):
    from app.services.search.field_options import FieldOptions

    client, name = index
    assert _count(client, name, "luces", FieldOptions()) == 0
    assert _count(client, name, "luces", FieldOptions(languages=("es",))) == 1


def test_the_language_field_does_not_touch_other_languages(index):
    from app.services.search.field_options import FieldOptions

    client, name = index
    assert _count(client, name, "song", FieldOptions(languages=("es",))) == 1
