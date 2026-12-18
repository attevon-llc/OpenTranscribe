"""Synonyms through the Refresh Search Analyzer API on a REAL OpenSearch (#1076 SQ-L).

Pending the wave run. Needs the stack started with the ``opensearch-synonyms`` mount
(``docker-compose.yml``): the test writes the rule file on the HOST side of that bind mount,
``$SEARCH_SYNONYMS_HOST_DIR`` (a ``--fresh`` stack's own ``.fresh/<name>/opensearch-synonyms``;
``run-integration-tests.sh`` reads it off the stack's OpenSearch container), else
``$MODEL_CACHE_DIR/opensearch-synonyms`` (the default stack). A rule added after the document was indexed makes the
query match, and removing it makes it stop, with no reindex and no index close in between.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest

from tests.fixtures.opensearch_test_index import delete_test_index

_OPENSEARCH_ABSENT = os.environ.get("SKIP_OPENSEARCH", "True").lower() == "true"
_HOST_DIR = Path(
    os.environ.get("SEARCH_SYNONYMS_HOST_DIR")
    or Path(os.environ.get("MODEL_CACHE_DIR", Path(__file__).resolve().parents[3] / "models"))
    / "opensearch-synonyms"
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        _OPENSEARCH_ABSENT, reason="No OpenSearch reachable (SKIP_OPENSEARCH): needs a cluster."
    ),
    pytest.mark.skipif(
        not _HOST_DIR.is_dir(), reason=f"{_HOST_DIR} is not the synonyms bind mount's host side."
    ),
]


@pytest.fixture
def index():
    from app.core.constants.search import SEARCH_SYNONYMS_FILE_NAME
    from app.services.opensearch_service import get_opensearch_client
    from app.services.search.index_admin import create_versioned_index
    from app.services.search.index_admin import current_target_spec
    from app.services.search.synonym_rules import render_rule_file

    client = get_opensearch_client()
    assert client is not None
    rule_file = _HOST_DIR / SEARCH_SYNONYMS_FILE_NAME
    previous = rule_file.read_text() if rule_file.is_file() else None
    rule_file.write_text(render_rule_file(enabled=False, rules=()))
    name = f"e2e-synonyms-{uuid.uuid4().hex[:8]}"
    try:
        create_versioned_index(name, current_target_spec())
        client.index(
            index=name,
            id="d",
            body={
                "file_uuid": "d",
                "chunk_index": 0,
                "language": "en",
                "content": "the automobile was fast",
            },
        )
        client.indices.refresh(index=name)
        yield client, name, rule_file
    finally:
        delete_test_index(client, name)
        rule_file.write_text(previous or render_rule_file(enabled=False, rules=()))


def _matches(client, name) -> int:
    body = {"query": {"match": {"content.syn": "car"}}}
    return int(client.count(index=name, body=body)["count"])


def test_a_rule_added_after_indexing_matches_after_a_refresh_and_stops_when_removed(index):
    from app.services.search.synonym_rules import render_rule_file
    from app.services.search.synonyms import refresh_search_analyzers

    client, name, rule_file = index
    assert _matches(client, name) == 0

    rule_file.write_text(render_rule_file(enabled=True, rules=["car, automobile"]))
    refresh_search_analyzers(client, name)
    assert _matches(client, name) == 1

    rule_file.write_text(render_rule_file(enabled=False, rules=["car, automobile"]))
    refresh_search_analyzers(client, name)
    assert _matches(client, name) == 0


def test_an_edit_without_a_refresh_changes_nothing(index):
    from app.services.search.synonym_rules import render_rule_file

    client, name, rule_file = index
    rule_file.write_text(render_rule_file(enabled=True, rules=["car, automobile"]))
    assert _matches(client, name) == 0
