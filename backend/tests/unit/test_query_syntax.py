"""The query-syntax parser: every grammar form, bounds, and the fallbacks (#1076 SQ-Q)."""

import pytest

from app.services.search import query_syntax
from app.services.search.query_syntax import Item
from app.services.search.query_syntax import QuerySyntaxError
from app.services.search.query_syntax import SyntaxQuery
from app.services.search.query_syntax import parse_query
from app.services.search.syntax_clause import SQS_FLAGS
from app.services.search.syntax_clause import build_syntax_text_query
from app.services.search.syntax_clause import query_string


def test_the_full_example_from_the_plan() -> None:
    parsed = parse_query('speaker:"Ana María" -budget "next quarter" OR roadmap')
    assert parsed.filters.speakers == ("Ana María",)
    assert parsed.excluded == (Item("budget"),)
    assert parsed.phrases == ("next quarter",)
    assert parsed.terms == ("roadmap",)
    assert parsed.or_groups == ((Item("next quarter", True),), (Item("roadmap"),))
    assert parsed.has_syntax
    assert query_string(parsed) == '"next quarter" | roadmap'
    assert parsed.semantic_text == "next quarter roadmap"


@pytest.mark.parametrize(
    ("raw", "from_", "to"),
    [
        ("date:2026-11", "2026-11-01", "2026-11-30T23:59:59.999"),
        ("date:2026-11-03", "2026-11-03", "2026-11-03T23:59:59.999"),
        ("date:2026", "2026-01-01", "2026-12-31T23:59:59.999"),
        ("date:>2026-01-01", "2026-01-02", None),
        ("date:<2026-01-01", None, "2025-12-31T23:59:59.999"),
        ("date:2026-01..2026-03", "2026-01-01", "2026-03-31T23:59:59.999"),
        ("date:>2026-01 date:<2026-06", "2026-02-01", "2026-05-31T23:59:59.999"),
    ],
)
def test_date_grammar(raw: str, from_: str | None, to: str | None) -> None:
    filters = parse_query(f"{raw} budget").filters
    assert (filters.date_from, filters.date_to) == (from_, to)


@pytest.mark.parametrize(
    "raw", ["date:2026-13", "date:2026-02-30", "date:soon", "date:2026-05..2026-01", "date:>x"]
)
def test_invalid_date_is_an_error_with_a_fixed_key(raw: str) -> None:
    with pytest.raises(QuerySyntaxError) as exc:
        parse_query(raw)
    assert exc.value.key == query_syntax.KEY_INVALID_DATE


def test_operators_map_onto_filters() -> None:
    parsed = parse_query("tag:legal tag:hr collection:Q3 type:audio|video lang:en-US speaker:Bob x")
    f = parsed.filters
    assert (f.tags, f.collection, f.file_types, f.language, f.speakers) == (
        ("legal", "hr"),
        "Q3",
        ("audio", "video"),
        "en-us",
        ("Bob",),
    )
    assert parsed.text == "x"
    assert not parsed.has_syntax


@pytest.mark.parametrize(
    ("raw", "key"),
    [
        ("type:podcast", query_syntax.KEY_INVALID_TYPE),
        ("lang:en_US", query_syntax.KEY_INVALID_LANGUAGE),
        ("lang:en lang:de", query_syntax.KEY_SINGLE_VALUE),
        ("collection:a collection:b", query_syntax.KEY_SINGLE_VALUE),
        (" ".join(f"tag:t{i}" for i in range(9)), query_syntax.KEY_TOO_MANY_VALUES),
    ],
)
def test_bad_operator_values(raw: str, key: str) -> None:
    with pytest.raises(QuerySyntaxError) as exc:
        parse_query(raw)
    assert exc.value.key == key


@pytest.mark.parametrize(
    "raw", ['"unbalanced quote', 'speaker:"Ana', "a " * 70, "x" * 2000, 'ok "x" -y OR ' * 80]
)
def test_unbalanced_or_oversized_input_is_plain_text(raw: str) -> None:
    parsed = parse_query(raw)
    assert not parsed.has_syntax
    assert parsed.text == raw.strip()
    assert parsed.filters == query_syntax.SyntaxFilters()


def test_unknown_operator_and_lowercase_or_stay_text() -> None:
    parsed = parse_query("foo:bar cats or dogs")
    assert not parsed.has_syntax
    assert parsed.text == "foo:bar cats or dogs"


def test_plain_query_text_is_untouched() -> None:
    assert parse_query("space  exploration").text == "space  exploration"
    assert not isinstance(parse_query("space  exploration").text, SyntaxQuery)


def test_a_dangling_or_is_a_word() -> None:
    for raw in ("OR budget", "budget OR", "OR"):
        parsed = parse_query(raw)
        assert not parsed.has_syntax and not parsed.or_groups
        assert parsed.text == raw


def test_lone_phrase_is_not_syntax_but_feeds_the_semantic_filter() -> None:
    parsed = parse_query('"next quarter"')
    assert not parsed.has_syntax
    assert parsed.single_phrase
    assert parsed.semantic_phrase == "next quarter"
    assert parsed.semantic_text == "next quarter"


def test_operator_injection_is_escaped_not_passed_through() -> None:
    parsed = parse_query('a+b (c) d~2 e* ex* "x\\y" -z q|r')
    rendered = query_string(parsed)
    assert "\\+" in rendered
    assert "\\(" in rendered and "\\)" in rendered
    assert "\\~" in rendered
    assert "\\|" in rendered
    assert '"x\\\\y"' in rendered
    assert "e\\*" in rendered  # too short for a prefix match: escaped
    assert " ex*" in rendered  # a 2+ character prefix is the one wildcard allowed


def test_syntax_clause_shape() -> None:
    parsed = parse_query('"next quarter" -budget')
    clause = build_syntax_text_query(parsed, ["content^3", "title^2"], None)
    must = clause["bool"]["must"][0]["simple_query_string"]
    assert must["flags"] == SQS_FLAGS
    assert must["default_operator"] == "and" and must["lenient"] is True
    assert "FUZZY" not in SQS_FLAGS and "NEAR" not in SQS_FLAGS and "SLOP" not in SQS_FLAGS
    assert clause["bool"]["must_not"][0]["multi_match"]["query"] == "budget"


def test_pure_exclusion_matches_everything_else() -> None:
    clause = build_syntax_text_query(parse_query("-budget"), ["content"], None)
    assert clause["bool"]["must"] == [{"match_all": {}}]


def test_fuzzy_terms_only_without_phrases_or_or() -> None:
    assert parse_query("plan -budget roadmap").fuzzy_terms == "plan roadmap"
    assert parse_query('plan "next quarter" -x').fuzzy_terms == ""
    assert parse_query("plan OR roadmap").fuzzy_terms == ""
