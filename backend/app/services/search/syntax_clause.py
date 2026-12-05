"""Render a :class:`ParsedQuery` as the text leg's OpenSearch clause (#1076 SQ-Q).

``simple_query_string`` is the documented query type that never throws on bad syntax
(https://docs.opensearch.org/latest/query-dsl/full-text/simple-query-string/). Even so, no raw
user text reaches it: every term is escaped here and the user's ``-word`` exclusions are separate
``must_not`` clauses, so the only operators in the string are the ones rendered below
(quoted phrase, ``|`` between OR groups, a trailing ``*`` prefix on a word of 2+ characters).
``FUZZY``, ``NEAR``, ``SLOP`` and ``NOT`` flags are not enabled: typo tolerance comes from the
plain builder's AND-fuzzy clause, passed in by the caller.
"""

from __future__ import annotations

from typing import Any

from app.services.search.query_syntax import Item
from app.services.search.query_syntax import ParsedQuery

SQS_FLAGS = "PHRASE|OR|PREFIX|WHITESPACE|ESCAPE"
_RESERVED = frozenset('+|-"*()~\\')


def _escape(word: str) -> str:
    return "".join(f"\\{char}" if char in _RESERVED else char for char in word)


def is_prefix_item(item: Item) -> bool:
    """A bare word of 3+ characters ending in ``*`` is a prefix match."""
    return not item.phrase and len(item.text) >= 3 and item.text.endswith("*")


def _render_item(item: Item) -> str:
    if item.phrase:
        return '"' + item.text.replace("\\", "\\\\") + '"'
    if is_prefix_item(item):
        return _escape(item.text[:-1]) + "*"
    return _escape(item.text)


def query_string(parsed: ParsedQuery) -> str:
    """The ``simple_query_string`` text for the positive part of the query."""
    groups = parsed.or_groups or (parsed.positives,)
    return " | ".join(" ".join(_render_item(item) for item in group) for group in groups)


def build_syntax_text_query(
    parsed: ParsedQuery,
    search_fields: list[str],
    fuzzy_clause: dict[str, Any] | None,
) -> dict[str, Any]:
    """The text-leg clause for a query that uses phrases, exclusions or OR.

    Args:
        parsed: The parsed query.
        search_fields: The same boosted field list the plain builder uses.
        fuzzy_clause: The plain builder's AND-fuzzy clause over ``parsed.fuzzy_terms``, or
            ``None`` when it must not be added.
    """
    if parsed.positives:
        positive: dict[str, Any] = {
            "simple_query_string": {
                "query": query_string(parsed),
                "fields": search_fields,
                "default_operator": "and",
                "flags": SQS_FLAGS,
                "lenient": True,
            }
        }
        if fuzzy_clause is not None:
            positive = {"bool": {"should": [positive, fuzzy_clause], "minimum_should_match": 1}}
    else:
        positive = {"match_all": {}}
    clause: dict[str, Any] = {"must": [positive]}
    if parsed.excluded:
        clause["must_not"] = [
            {"multi_match": {"query": item.text, "fields": search_fields, "type": "phrase"}}
            for item in parsed.excluded
        ]
    return {"bool": clause}
