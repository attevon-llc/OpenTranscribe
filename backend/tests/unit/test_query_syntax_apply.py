"""Merging a query's operators with the endpoint's explicit filters (#1076 SQ-Q)."""

from unittest.mock import MagicMock

from app.services.search.query_syntax import SyntaxQuery
from app.services.search.query_syntax_apply import apply_query_syntax


def _apply(q: str, **explicit: object) -> tuple[str, dict, list[str]]:
    kwargs = {"speakers": None, "tags": None, "language": None, "collection_id": None, **explicit}
    return apply_query_syntax(
        MagicMock(), user_id=1, organization_id=None, q=q, filter_kwargs=kwargs
    )


def test_operators_become_filters() -> None:
    text, merged, ignored = _apply("speaker:Ana lang:de budget")
    assert (text, merged["speakers"], merged["language"], ignored) == (
        "budget",
        ["Ana"],
        "de",
        [],
    )
    assert not isinstance(text, SyntaxQuery)


def test_explicit_parameter_wins_and_is_reported() -> None:
    _text, merged, ignored = _apply("speaker:Ana date:2026-01 budget", speakers=["Bob"])
    assert merged["speakers"] == ["Bob"]
    assert merged["date_from"] == "2026-01-01"
    assert ignored == ["speaker"]


def test_syntax_query_carries_its_parse() -> None:
    text, _merged, _ignored = _apply('"next quarter" -budget')
    assert isinstance(text, SyntaxQuery)
    assert text.parsed.excluded[0].text == "budget"
    assert text.strip() is text


def test_plain_query_is_the_same_string() -> None:
    text, merged, ignored = _apply("  space exploration ")
    assert (text, ignored) == ("space exploration", [])
    assert merged["speakers"] is None
