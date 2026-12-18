"""``/search`` and ``/search/facets`` parse their filters with one dependency (#1076 SQ-P).

They used to declare the same fourteen query parameters twice, with different descriptions and
their own copies of the date and collection checks; a signature-diff test caught a missing
name but not a drifted check. Now the generated contract must list the same filter parameters,
with the same descriptions and schemas, for both routes.
"""

from __future__ import annotations

import json
from functools import cache
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi import HTTPException

from app.api.endpoints.search import search as search_endpoints
from app.api.endpoints.search.search_params import search_filter_params

pytestmark = [pytest.mark.unit]

#: `/search` parameters that are not filters (paging, ranking, which result sources).
_SEARCH_ONLY = {"q", "page", "page_size", "sort_by", "sort_order", "search_mode"}
_SEARCH_ONLY |= {"result_type", "sources"}
_FILTERS = {
    "speakers",
    "tags",
    "date_from",
    "date_to",
    "file_type",
    "collection_id",
    "collection_uuid",
    "min_duration",
    "max_duration",
    "min_file_size",
    "max_file_size",
    "language",
    "title_filter",
    "file_uuid",
}


@cache
def _contract() -> dict[str, Any]:
    app = FastAPI()
    app.include_router(search_endpoints.router, prefix="/search")
    paths: dict[str, Any] = app.openapi()["paths"]
    return paths


def _params(path: str) -> dict[str, tuple[str | None, str]]:
    return {
        p["name"]: (p.get("description"), json.dumps(p["schema"], sort_keys=True))
        for p in _contract()[path]["get"]["parameters"]
    }


def test_both_routes_list_the_same_filter_parameters_described_the_same_way():
    search = {k: v for k, v in _params("/search").items() if k not in _SEARCH_ONLY}
    facets = {k: v for k, v in _params("/search/facets").items() if k != "q"}

    assert set(search) == _FILTERS
    assert facets == search


@pytest.mark.parametrize("bound", ["date_from", "date_to"])
def test_an_unparseable_date_is_a_400_for_both_routes(bound):
    with pytest.raises(HTTPException) as caught:
        search_filter_params(**_defaults(**{bound: "last tuesday"}))

    assert caught.value.status_code == 400
    assert bound in str(caught.value.detail)


def test_both_collection_forms_together_are_a_400():
    with pytest.raises(HTTPException) as caught:
        search_filter_params(**_defaults(collection_id=3, collection_uuid=uuid4()))

    assert caught.value.status_code == 400


def test_valid_filters_pass_through_unchanged():
    parsed = search_filter_params(
        **_defaults(speakers=["Ann"], date_from="2026-01-01", min_duration=5.0)
    )

    assert parsed.speakers == ["Ann"]
    assert parsed.date_from == "2026-01-01"
    assert parsed.min_duration == 5.0
    assert parsed.collection_id is None


def _defaults(**overrides: Any) -> dict[str, Any]:
    return dict.fromkeys(_FILTERS) | overrides
