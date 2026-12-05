"""What a search query asks to FIND, read off the one parser (#1076 SQ-H).

The search box's syntax is parsed once, by ``query_syntax.parse_query``. Everything that must
agree with the results page about which words a query is looking for reads this module instead
of splitting the raw string again:

* the snippet highlighters (``highlighting``, ``result_processing``): a ``-word`` is not a word to
  mark, a ``"quoted phrase"`` is one thing to mark, not two;
* the in-file find bar, through the ``query`` view that ``/search/count`` and ``/search`` return,
  so a hit on the results page is findable in the transcript by the same rules.

A query that is a plain ``str`` (RAG chat, other callers) has no syntax: its words are the
whitespace-separated pieces, as before.
"""

from __future__ import annotations

from app.services.search.query_syntax import MAX_TOKENS
from app.services.search.query_syntax import Item
from app.services.search.query_syntax import SyntaxQuery
from app.services.search.syntax_clause import is_prefix_item


def positive_items(query: str) -> tuple[Item, ...]:
    """The words and phrases the query wants to find, in query order."""
    if isinstance(query, SyntaxQuery):
        return query.parsed.positives
    return tuple(Item(word) for word in (query or "").replace('"', " ").split()[:MAX_TOKENS])


def excluded_items(query: str) -> tuple[Item, ...]:
    """The ``-word`` / ``-"phrase"`` exclusions; only a parsed query has any."""
    if isinstance(query, SyntaxQuery):
        return query.parsed.excluded
    return ()


def highlight_terms(query: str) -> list[str]:
    """Strings to mark in a snippet: bare words (``*`` suffix dropped) and whole phrases."""
    return [item.text[:-1] if is_prefix_item(item) else item.text for item in positive_items(query)]


def highlight_words(query: str) -> list[str]:
    """``highlight_terms`` with each phrase split into its words, for the stem-based marker."""
    return [word for term in highlight_terms(query) for word in term.split()]


def _view_item(item: Item) -> dict[str, object]:
    prefix = is_prefix_item(item)
    return {
        "text": item.text[:-1] if prefix else item.text,
        "phrase": item.phrase,
        "prefix": prefix,
    }


def match_view(query: str) -> dict[str, list[dict[str, object]]]:
    """The wire shape the SPA matches transcript text against: ``include`` and ``exclude``."""
    return {
        "include": [_view_item(item) for item in positive_items(query)],
        "exclude": [_view_item(item) for item in excluded_items(query)],
    }
