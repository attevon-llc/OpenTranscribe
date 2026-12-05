"""Resolving the optional search fields (#1076 SQ-L): bounded, tenant-scoped, cached on the corpus version."""

import pytest
from opensearchpy.exceptions import OpenSearchException

from app.services.search import field_options
from app.services.search.field_options import FieldOptions
from app.services.search.field_options import resolve_field_options
from app.services.search.language_fields import SEARCH_LANGUAGE_FIELDS
from tests.fixtures.space_handles import named_space
from tests.fixtures.space_handles import original_space

ORG_FILTER = {"term": {"organization_id": 7}}
LANG_FILTER = {"term": {"language": "es"}}


class _Client:
    def __init__(self, languages=("es", "fr"), error=None):
        self.bodies: list[dict] = []
        self.indices: list[str] = []
        self._languages = languages
        self._error = error

    def search(self, index, body):
        self.indices.append(index)
        self.bodies.append(body)
        if self._error:
            raise self._error
        buckets = [{"key": lang, "doc_count": 3} for lang in self._languages]
        return {"aggregations": {"languages": {"buckets": buckets}}}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    field_options._cache.clear()
    monkeypatch.setattr(field_options, "synonyms_active", lambda: False)
    version = {"value": "1"}
    monkeypatch.setattr(field_options, "_corpus_version", lambda: version["value"])
    return version


def test_the_aggregation_runs_under_the_callers_filters_and_only_asks_for_the_bounded_set():
    client = _Client()
    options = resolve_field_options(client, [ORG_FILTER], original_space())
    assert options == FieldOptions(languages=("es", "fr"), synonyms=False)
    (body,) = client.bodies
    assert body["size"] == 0
    assert ORG_FILTER in body["query"]["bool"]["filter"]
    terms = body["aggs"]["languages"]["terms"]
    assert terms["field"] == "language"
    assert terms["include"] == list(SEARCH_LANGUAGE_FIELDS)
    assert terms["size"] == len(SEARCH_LANGUAGE_FIELDS)


def test_a_repeat_under_the_same_filters_and_corpus_version_does_not_ask_again(_isolated):
    client = _Client()
    resolve_field_options(client, [ORG_FILTER], original_space())
    resolve_field_options(client, [ORG_FILTER], original_space())
    assert len(client.bodies) == 1


def test_a_new_corpus_version_makes_the_cached_answer_unreachable(_isolated):
    client = _Client()
    resolve_field_options(client, [ORG_FILTER], original_space())
    _isolated["value"] = "2"
    client._languages = ("es", "fr", "de")
    assert resolve_field_options(client, [ORG_FILTER], original_space()).languages == (
        "de",
        "es",
        "fr",
    )
    assert len(client.bodies) == 2


def test_other_filters_never_share_an_answer():
    client = _Client()
    resolve_field_options(client, [ORG_FILTER], original_space())
    resolve_field_options(client, [{"term": {"organization_id": 8}}], original_space())
    assert len(client.bodies) == 2


def test_a_language_filter_names_its_own_field_without_asking_opensearch():
    client = _Client()
    assert resolve_field_options(client, [LANG_FILTER, ORG_FILTER], original_space()).languages == (
        "es",
    )
    assert client.bodies == []


def test_a_language_without_a_field_adds_none():
    client = _Client()
    assert (
        resolve_field_options(client, [{"term": {"language": "en"}}], original_space()).languages
        == ()
    )
    assert client.bodies == []


def test_an_aggregation_failure_searches_content_only_and_is_not_cached():
    client = _Client(error=OpenSearchException("down"))
    assert resolve_field_options(client, [ORG_FILTER], original_space()).languages == ()
    client._error = None
    assert resolve_field_options(client, [ORG_FILTER], original_space()).languages == ("es", "fr")


def test_no_client_still_reports_the_synonym_switch(monkeypatch):
    monkeypatch.setattr(field_options, "synonyms_active", lambda: True)
    assert resolve_field_options(None, [ORG_FILTER], original_space()) == FieldOptions(
        synonyms=True
    )


def test_the_corpus_languages_are_read_from_the_tenants_alias_and_cached_per_alias(_isolated):
    client = _Client()
    named = named_space("mpnet-768-w128-bbbbbbbb", None)

    resolve_field_options(client, [ORG_FILTER], original_space())
    resolve_field_options(client, [ORG_FILTER], named)
    resolve_field_options(client, [ORG_FILTER], named)

    assert client.indices == ["transcript_search", "transcript_search__mpnet-768-w128-bbbbbbbb"]
