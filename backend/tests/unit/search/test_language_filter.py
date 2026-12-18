"""A language filter and a stored language are compared as the same code (audit D7).

``lang:en-US``, ``lang:english`` and ``?language=EN`` were sent as exact terms against a stored
``en`` and matched nothing. Both sides go through ``normalize_language``; a value it cannot
identify is refused, because dropping the filter would widen the results to every language.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from app.api.endpoints.search.search_params import search_filter_params
from app.models.media import MediaFile
from app.services.search.file_index_metadata import FileIndexMetadata
from app.services.search.filters import facet_selection_clauses
from app.services.search.query_syntax import QuerySyntaxError
from app.services.search.query_syntax import parse_query

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("spelling", ["en", "EN", "en-US", "en-us", "english", "English"])
def test_the_syntax_filter_matches_the_stored_code(spelling):
    assert parse_query(f"lang:{spelling} budget").filters.language == "en"


def test_the_syntax_filter_refuses_a_value_that_names_no_language():
    with pytest.raises(QuerySyntaxError):
        parse_query("lang:zzzz budget")


@pytest.mark.parametrize("spelling", ["EN", "en-US", "english"])
def test_the_selection_clause_term_is_the_stored_code(spelling):
    clauses = facet_selection_clauses(language=spelling)

    assert clauses["language"] == [{"term": {"language": "en"}}]


def test_the_selection_clause_never_widens_on_an_unknown_language():
    with pytest.raises(ValueError, match="zzzz"):
        facet_selection_clauses(language="zzzz")


def _params(**overrides: Any):
    kwargs: dict[str, Any] = dict.fromkeys(
        (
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
        )
    )
    kwargs.update(overrides)
    return search_filter_params(**kwargs)


def test_the_language_parameter_is_normalised():
    assert _params(language="EN").language == "en"
    assert _params(language=None).language is None


def test_an_unknown_language_parameter_is_a_400():
    with pytest.raises(HTTPException) as exc:
        _params(language="zzzz")

    assert exc.value.status_code == 400


@pytest.mark.parametrize(
    ("stored", "indexed"), [("en-US", "en"), ("EN", "en"), (None, "en"), ("", "en"), ("de", "de")]
)
def test_the_indexed_language_is_the_normalised_code(monkeypatch, stored, indexed):
    from app.services.access import permission_service
    from app.services.files import file_availability

    monkeypatch.setattr(
        permission_service.PermissionService, "get_users_with_file_access", lambda db, fid: [1]
    )
    monkeypatch.setattr(file_availability, "index_availability", lambda mf: "available")
    media_file = MediaFile(
        id=1,
        title="t",
        filename="f.mp3",
        file_tags=[],
        creation_date=None,
        upload_time=None,
        language=stored,
        content_type="audio/mpeg",
        duration=1.0,
        file_size=1,
        collection_memberships=[],
        organization_id=None,
    )

    assert FileIndexMetadata.from_media_file(MagicMock(), media_file).language == indexed
