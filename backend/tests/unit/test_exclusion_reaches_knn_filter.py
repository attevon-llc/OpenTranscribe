"""An excluded word must reach the semantic leg INSIDE the kNN filter (#1076 SQ-Q).

A ``must_not`` around the clause would only trim the k neighbours already chosen.
"""

from collections.abc import Iterator
from unittest.mock import MagicMock

import pytest

from app.services.search import semantic_clause
from app.services.search.query_syntax import SyntaxQuery
from app.services.search.query_syntax import parse_query
from tests.fixtures.space_handles import ServerSideProvider
from tests.fixtures.space_handles import original_space

ACL = {"term": {"accessible_user_ids": 1}}


@pytest.fixture
def remote_provider() -> Iterator[MagicMock]:
    provider = MagicMock()
    provider.server_side = False
    provider.spec.model = "m"
    provider.spec.revision = None
    provider.embed_query.side_effect = lambda text: [float(len(text))]
    semantic_clause.clear_query_vector_cache()
    yield provider
    semantic_clause.clear_query_vector_cache()


def test_exclusion_is_a_must_not_inside_knn_filter(remote_provider: MagicMock) -> None:
    query = SyntaxQuery(parse_query("roadmap -budget"))
    clause = semantic_clause.semantic_clause(
        query, 10, space=original_space(remote_provider), model_id=None, filters=[ACL]
    )
    assert clause is not None
    knn = clause["knn"]["embedding"]
    assert knn["filter"]["bool"]["must_not"] == [{"match_phrase": {"content": "budget"}}]
    assert knn["filter"]["bool"]["filter"] == [ACL]
    assert remote_provider.embed_query.call_args.args[0] == "roadmap"


def test_exclusion_reaches_neural_clause_too() -> None:
    query = SyntaxQuery(parse_query('"a b" -c d'))
    clause = semantic_clause.semantic_clause(
        query, 5, space=original_space(ServerSideProvider()), model_id="mid", filters=[ACL]
    )
    assert clause is not None
    spec = clause["neural"]["embedding"]
    assert spec["query_text"] == "a b d"
    assert spec["filter"]["bool"]["must_not"] == [{"match_phrase": {"content": "c"}}]


def test_lone_phrase_becomes_a_must_inside_the_filter(remote_provider: MagicMock) -> None:
    query = SyntaxQuery(parse_query('"next quarter"'))
    clause = semantic_clause.semantic_clause(
        query, 10, space=original_space(remote_provider), model_id=None, filters=None
    )
    assert clause is not None
    flt = clause["knn"]["embedding"]["filter"]["bool"]
    assert flt == {"must": [{"match_phrase": {"content": "next quarter"}}]}


def test_plain_query_filter_is_unchanged(remote_provider: MagicMock) -> None:
    clause = semantic_clause.semantic_clause(
        "roadmap", 10, space=original_space(remote_provider), model_id=None, filters=[ACL]
    )
    assert clause is not None
    assert clause["knn"]["embedding"]["filter"] == {"bool": {"filter": [ACL]}}
