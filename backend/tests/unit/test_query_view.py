"""What a query looks for is read off the one parser, by highlighters and the find bar (#1076 SQ-H).

The in-file find bar and the snippet highlighters used to split the raw query on whitespace, so
``"next quarter" -budget`` marked the words ``"next``, ``quarter"`` and ``-budget`` (the excluded
word included). Both now read ``query_view``.
"""

from unittest.mock import MagicMock

from app.services.search.highlighting import build_word_patterns
from app.services.search.query_syntax_apply import apply_query_syntax
from app.services.search.query_view import highlight_terms
from app.services.search.query_view import match_view
from app.services.search.result_processing import _process_inner_hits


def _text(raw: str) -> str:
    """The search text the endpoint hands the service for ``raw``."""
    text, _filters, _ignored = apply_query_syntax(
        MagicMock(),
        user_id=1,
        organization_id=None,
        q=raw,
        filter_kwargs={"speakers": None, "tags": None, "language": None, "collection_id": None},
    )
    return text


def _item(text: str, *, phrase: bool = False, prefix: bool = False) -> dict[str, object]:
    return {"text": text, "phrase": phrase, "prefix": prefix}


def test_plain_query_is_its_words() -> None:
    assert match_view(_text("budget  review")) == {
        "include": [_item("budget"), _item("review")],
        "exclude": [],
    }


def test_phrase_exclusion_or_and_prefix() -> None:
    view = match_view(_text('"next quarter" OR plan* -budget -"old plan"'))
    assert view["include"] == [
        _item("next quarter", phrase=True),
        _item("plan", prefix=True),
    ]
    assert view["exclude"] == [_item("budget"), _item("old plan", phrase=True)]


def test_operators_are_filters_not_words() -> None:
    assert match_view(_text("speaker:Ana lang:de budget"))["include"] == [_item("budget")]


def test_a_lone_quoted_phrase_is_one_phrase() -> None:
    assert match_view(_text('"next quarter"'))["include"] == [_item("next quarter", phrase=True)]


def test_unbalanced_quote_is_plain_words_without_the_quote_mark() -> None:
    assert match_view(_text('say "hello'))["include"] == [_item("say"), _item("hello")]


def test_a_plain_string_from_another_caller_is_never_parsed() -> None:
    assert highlight_terms("a -b") == ["a", "-b"]


def test_highlight_terms_drop_exclusions_and_keep_phrases_whole() -> None:
    assert highlight_terms(_text('"next quarter" plan* -budget')) == ["next quarter", "plan"]


def test_excluded_word_is_not_a_highlight_pattern() -> None:
    patterns = build_word_patterns(_text("plan -budget"), "en")
    assert [word for word, _p, _s in patterns] == ["plan"]


def test_phrase_pattern_needs_adjacent_words() -> None:
    ((_word, pattern, _stem),) = build_word_patterns(_text('"next quarter"'), "en")
    assert pattern.search("planning for the next  quarter again")
    assert not pattern.search("next year, then a quarter")


def test_synthetic_snippet_marks_the_phrase_and_not_the_excluded_word() -> None:
    hit = {
        "_id": "chunk-1",
        "_source": {"content": "We cover the next quarter plan; budget comes later."},
        "_score": 0.0,
    }
    occurrences, *_ = _process_inner_hits([hit], 1.0, _text('"next quarter" -budget'), "en")
    assert occurrences[0].has_keyword_match
    assert "<mark>next quarter</mark>" in occurrences[0].snippet
    assert "<mark>budget</mark>" not in occurrences[0].snippet
    assert occurrences[0].chunk_id == "chunk-1"
