"""A query that uses no syntax builds the byte-identical OpenSearch body it built before SQ-Q (#1076).

The fixture was captured from the tree BEFORE the query-syntax parser landed; it must never be
regenerated to make this pass. A plain query keeps the tuned should-clause builder
(``query_building._build_text_query``, fixed through #606) and so every existing gate number.
"""

import json
from pathlib import Path

import pytest

from app.services.search import query_building
from app.services.search.collapse_bodies import _build_collapsed_bm25_body

_FIXTURES = Path(__file__).parent.parent / "fixtures"
_QUERIES: list[str] = json.loads((_FIXTURES / "plain_queries.json").read_text())
_EXPECTED: dict = json.loads((_FIXTURES / "plain_query_bodies.json").read_text())


def test_fixture_covers_forty_queries() -> None:
    assert len(_QUERIES) == 40
    assert set(_QUERIES) == set(_EXPECTED)


@pytest.mark.parametrize("query", _QUERIES)
def test_plain_query_body_is_byte_identical(query: str) -> None:
    text = query_building._build_text_query(query, query_building._get_search_fields(False))
    body = _build_collapsed_bm25_body(query, [], 1, 20, False)
    assert json.dumps(text, sort_keys=True) == json.dumps(_EXPECTED[query]["text"], sort_keys=True)
    assert json.dumps(body, sort_keys=True) == json.dumps(
        _EXPECTED[query]["bm25_body"], sort_keys=True
    )
