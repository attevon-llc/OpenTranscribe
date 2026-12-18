"""Which BM25 fields a search names once languages and synonyms are in play (#1076 SQ-L)."""

from app.services.search.field_options import FieldOptions
from app.services.search.query_building import _get_search_fields

BASE = ["content^3", "content.exact^2", "title^2", "speaker^3"]


def test_no_options_is_the_field_list_as_it_was_before_sq_l():
    assert _get_search_fields(False) == BASE
    assert _get_search_fields(False, options=FieldOptions()) == BASE


def test_each_language_adds_its_own_field_after_the_content_fields():
    fields = _get_search_fields(False, options=FieldOptions(languages=("es", "fr")))
    assert fields == [
        "content^3",
        "content.exact^2",
        "content_es^3",
        "content_fr^3",
        "title^2",
        "speaker^3",
    ]


def test_synonyms_add_content_syn_and_nothing_else():
    fields = _get_search_fields(False, options=FieldOptions(synonyms=True))
    assert fields == ["content^3", "content.exact^2", "content.syn^2", "title^2", "speaker^3"]


def test_bm25_only_mode_keeps_the_language_and_synonym_fields():
    fields = _get_search_fields(
        True, use_exact=True, options=FieldOptions(languages=("de",), synonyms=True)
    )
    assert fields == ["content.exact^3", "content_de^3", "content.syn^2", "title^2"]


def test_a_search_that_deselects_content_gets_no_content_fields_at_all():
    fields = _get_search_fields(
        False,
        sources=frozenset({"title"}),
        options=FieldOptions(languages=("es",), synonyms=True),
    )
    assert fields == ["title^2"]
