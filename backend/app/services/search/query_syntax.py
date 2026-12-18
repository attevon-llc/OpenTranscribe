"""The search box's query syntax: one parser, no OpenSearch query-string passthrough (#1076 SQ-Q).

Supported, and nothing else:

* ``"a phrase"`` anywhere in the query, ``-word`` / ``-"a phrase"`` to exclude, an uppercase
  ``OR`` between two terms (a lowercase "or" stays a word).
* Operators ``speaker:`` ``tag:`` ``collection:`` ``date:`` ``type:`` ``lang:``, each with a bare
  or ``"quoted"`` value. They map onto the existing filter parameters of the search endpoint.
* ``date:2026-11``, ``date:2026-11-03``, ``date:2026``, ``date:>2026-01-01``, ``date:<2026-01-01``
  and ``date:2026-01..2026-03``. An invalid date raises :class:`QuerySyntaxError`.

The parser never builds a query string for OpenSearch from raw input: it returns structure
(:class:`ParsedQuery`) and ``syntax_clause`` renders it, escaping every term. An unknown
``foo:bar`` stays text, and unbalanced quotes fall back to plain text instead of raising.
Parsing is bounded by :data:`MAX_QUERY_CHARS` and :data:`MAX_TOKENS`; beyond them the query is
treated as plain text.

A query that uses no syntax keeps its exact text, so the tuned plain-query builder
(``query_building._build_text_query``) answers it byte for byte as before. The result is handed
down the existing search call chain as a :class:`SyntaxQuery` (a ``str`` that carries its
:class:`ParsedQuery`), so only the endpoint that parsed a query opts into the syntax path;
RAG chat and every other caller keep passing plain strings.

The tokenizer is a small scanner rather than ``shlex``: non-POSIX ``shlex`` does not group a
quote that follows ``speaker:`` and POSIX ``shlex`` drops the quote marks that tell a phrase
from a word.
"""

from __future__ import annotations

import calendar
import datetime
from dataclasses import dataclass
from dataclasses import field

from app.core.exceptions import InvalidInputError
from app.utils.language import normalize_language

MAX_QUERY_CHARS = 1024
MAX_TOKENS = 64
MAX_VALUES_PER_OPERATOR = 8

OPERATORS = ("speaker", "tag", "collection", "date", "type", "lang")
_FILE_TYPES = frozenset({"audio", "video"})
_END_OF_DAY = "T23:59:59.999"

KEY_INVALID_DATE = "search.syntax.invalid_date"
KEY_INVALID_TYPE = "search.syntax.invalid_type"
KEY_INVALID_LANGUAGE = "search.syntax.invalid_language"
KEY_TOO_MANY_VALUES = "search.syntax.too_many_values"
KEY_SINGLE_VALUE = "search.syntax.single_value"


class QuerySyntaxError(InvalidInputError):
    """An operator was given a value it cannot take: a 400 ``{"code": key, "operator": name}``.

    A :class:`DomainError`, so ``main.py`` renders the detail built here and no endpoint has to
    rebuild a response from the caught exception. ``key`` is one of the fixed ``KEY_*`` i18n
    codes above and ``operator`` one of :data:`OPERATORS`: nothing in it is caller text.
    """

    def __init__(self, key: str, operator: str) -> None:
        """Name the offending ``key`` and ``operator``."""
        super().__init__({"code": key, "operator": operator})
        self.key = key
        self.operator = operator


@dataclass(frozen=True)
class Item:
    """One positive term: a bare word, or a quoted phrase."""

    text: str
    phrase: bool = False


@dataclass(frozen=True)
class SyntaxFilters:
    """Filters the operators asked for, in the units of the endpoint's own parameters."""

    speakers: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    collection: str | None = None
    date_from: str | None = None
    date_to: str | None = None
    file_types: tuple[str, ...] = ()
    language: str | None = None


@dataclass(frozen=True)
class ParsedQuery:
    """What a raw query means.

    ``text`` is the query with the operators removed (what the legacy ``clean_query`` was);
    ``terms`` / ``phrases`` / ``excluded`` are its parts, ``or_groups`` the positive items split
    at each ``OR`` (empty when there is none), and ``has_syntax`` whether the text leg must
    leave the plain-query builder. A lone quoted phrase is not ``has_syntax``: the plain
    builder already answers it exactly, and only the semantic leg treats it specially.
    """

    text: str
    terms: tuple[str, ...] = ()
    phrases: tuple[str, ...] = ()
    excluded: tuple[Item, ...] = ()
    or_groups: tuple[tuple[Item, ...], ...] = ()
    positives: tuple[Item, ...] = ()
    filters: SyntaxFilters = field(default_factory=SyntaxFilters)
    has_syntax: bool = False
    single_phrase: bool = False

    @property
    def semantic_text(self) -> str:
        """The text to embed: operators, exclusions and quote marks stripped."""
        if not self.has_syntax and not self.single_phrase:
            return self.text
        return " ".join(item.text for item in self.positives)

    @property
    def semantic_phrase(self) -> str | None:
        """A phrase the semantic leg must contain: only for a query that is one quoted phrase."""
        return self.positives[0].text if self.single_phrase else None

    @property
    def fuzzy_terms(self) -> str:
        """The words the typo-tolerant clause may run over, or ``""`` when it must not.

        Phrases and OR groups narrow the match differently from "every word fuzzily"; adding the
        AND-fuzzy clause beside them would widen it past what the user asked.
        """
        if self.phrases or self.or_groups:
            return ""
        return " ".join(self.terms)


class SyntaxQuery(str):
    """The residual query text, carrying the :class:`ParsedQuery` it came from.

    Behaves as the plain string everywhere (truthiness, ``in``, logging); the text-leg and
    semantic-leg builders look for ``.parsed`` and take the syntax path only when it is there.
    """

    parsed: ParsedQuery

    def __new__(cls, parsed: ParsedQuery) -> SyntaxQuery:
        """Build the string from the parsed query's text and keep the parse on it."""
        obj = super().__new__(cls, parsed.text)
        obj.parsed = parsed
        return obj

    def strip(self, chars: str | None = None) -> str:
        """Keep the parse across the ``query.strip()`` calls the search chain already makes."""
        if chars is None and self == str.strip(self):
            return self
        return str.strip(self, chars)


def parse_query(raw: str) -> ParsedQuery:
    """Parse ``raw``; raises :class:`QuerySyntaxError` only for an invalid operator value."""
    raw = raw or ""
    plain = ParsedQuery(text=raw.strip())
    if len(raw) > MAX_QUERY_CHARS:
        return plain
    tokens = _tokenize(raw)
    if tokens is None or len(tokens) > MAX_TOKENS:
        return plain

    operator_values: dict[str, list[str]] = {name: [] for name in OPERATORS}
    stream: list[tuple[str, Item | None]] = []  # kind in {"pos", "neg", "or"}
    for token in tokens:
        _classify(token, operator_values, stream)

    filters = _build_filters(operator_values)
    has_operators = any(operator_values.values())
    stream = _resolve_or_markers(stream)
    positives = tuple(item for kind, item in stream if kind == "pos" and item is not None)
    excluded = tuple(item for kind, item in stream if kind == "neg" and item is not None)
    or_groups = _split_or_groups(stream)
    phrases = tuple(item.text for item in positives if item.phrase)
    terms = tuple(item.text for item in positives if not item.phrase)

    single_phrase = len(positives) == 1 and positives[0].phrase and not excluded and not or_groups
    has_syntax = bool((phrases or excluded or or_groups) and not single_phrase)
    if not has_syntax and not has_operators and not single_phrase:
        return plain
    text = " ".join(_render(kind, item) for kind, item in stream)
    return ParsedQuery(
        text=text,
        terms=terms,
        phrases=phrases,
        excluded=excluded,
        or_groups=or_groups,
        positives=positives,
        filters=filters,
        has_syntax=has_syntax,
        single_phrase=single_phrase,
    )


def _tokenize(raw: str) -> list[str] | None:
    """Split on whitespace outside double quotes, keeping the quote marks; ``None`` if unbalanced."""
    tokens: list[str] = []
    buf: list[str] = []
    in_quote = False
    for char in raw:
        if char == '"':
            in_quote = not in_quote
            buf.append(char)
        elif char.isspace() and not in_quote:
            if buf:
                tokens.append("".join(buf))
                buf = []
        else:
            buf.append(char)
    if in_quote:
        return None
    if buf:
        tokens.append("".join(buf))
    return tokens


def _is_quoted(text: str) -> bool:
    return len(text) >= 2 and text[0] == '"' and text[-1] == '"' and '"' not in text[1:-1]


def _classify(
    token: str,
    operator_values: dict[str, list[str]],
    stream: list[tuple[str, Item | None]],
) -> None:
    negative = len(token) > 1 and token.startswith("-")
    body = token[1:] if negative else token
    if not negative:
        name, sep, value = body.partition(":")
        if sep and name.lower() in operator_values:
            value = value[1:-1] if _is_quoted(value) else value.replace('"', "")
            if value.strip():
                operator_values[name.lower()].append(value.strip())
                return
    if body == "OR" and not negative:
        stream.append(("or", None))
        return
    if _is_quoted(body):
        phrase = body[1:-1].strip()
        if phrase:
            stream.append(("neg" if negative else "pos", Item(phrase, phrase=True)))
        return
    stream.extend(
        ("neg" if negative else "pos", Item(word)) for word in body.replace('"', " ").split()
    )


def _resolve_or_markers(
    stream: list[tuple[str, Item | None]],
) -> list[tuple[str, Item | None]]:
    """An ``OR`` joins two positive items; anywhere else it is just the word."""
    resolved: list[tuple[str, Item | None]] = []
    for index, (kind, item) in enumerate(stream):
        if kind != "or":
            resolved.append((kind, item))
            continue
        before = resolved[-1][0] if resolved else ""
        after = stream[index + 1][0] if index + 1 < len(stream) else ""
        if before == "pos" and after == "pos":
            resolved.append(("or", None))
        else:
            resolved.append(("pos", Item("OR")))
    return resolved


def _split_or_groups(stream: list[tuple[str, Item | None]]) -> tuple[tuple[Item, ...], ...]:
    if not any(kind == "or" for kind, _ in stream):
        return ()
    groups: list[list[Item]] = [[]]
    for kind, item in stream:
        if kind == "or":
            groups.append([])
        elif kind == "pos" and item is not None:
            groups[-1].append(item)
    return tuple(tuple(group) for group in groups if group)


def _render(kind: str, item: Item | None) -> str:
    if kind == "or" or item is None:
        return "OR"
    body = f'"{item.text}"' if item.phrase else item.text
    return f"-{body}" if kind == "neg" else body


def _build_filters(values: dict[str, list[str]]) -> SyntaxFilters:
    for name, found in values.items():
        if len(found) > MAX_VALUES_PER_OPERATOR:
            raise QuerySyntaxError(KEY_TOO_MANY_VALUES, name)
    for name in ("collection", "lang"):
        if len(values[name]) > 1:
            raise QuerySyntaxError(KEY_SINGLE_VALUE, name)
    date_from, date_to = _merge_dates(values["date"])
    return SyntaxFilters(
        speakers=tuple(values["speaker"]),
        tags=tuple(values["tag"]),
        collection=values["collection"][0] if values["collection"] else None,
        date_from=date_from,
        date_to=date_to,
        file_types=_parse_file_types(values["type"]),
        language=_parse_language(values["lang"][0]) if values["lang"] else None,
    )


def _parse_file_types(values: list[str]) -> tuple[str, ...]:
    found: list[str] = []
    for value in values:
        for part in value.lower().split("|"):
            if part not in _FILE_TYPES:
                raise QuerySyntaxError(KEY_INVALID_TYPE, "type")
            if part not in found:
                found.append(part)
    return tuple(found)


def _parse_language(value: str) -> str:
    parts = value.lower().split("-")
    if len(value) > 12 or not all(part.isalpha() and part.isascii() for part in parts):
        raise QuerySyntaxError(KEY_INVALID_LANGUAGE, "lang")
    # The index stores the bare code (``en``), so ``en-US`` and ``english`` must reach it as
    # ``en``; a value that names no language is refused, never dropped (which would widen).
    code = normalize_language(value)
    if code is None:
        raise QuerySyntaxError(KEY_INVALID_LANGUAGE, "lang")
    return code


def _period(text: str) -> tuple[datetime.date, datetime.date]:
    """First and last day of a ``YYYY``, ``YYYY-MM`` or ``YYYY-MM-DD`` period."""
    try:
        parts = text.split("-")
        if len(parts) == 1 and len(text) == 4:
            year = int(text)
            return datetime.date(year, 1, 1), datetime.date(year, 12, 31)
        if len(parts) == 2 and len(parts[0]) == 4 and len(parts[1]) == 2:
            year, month = int(parts[0]), int(parts[1])
            return (
                datetime.date(year, month, 1),
                datetime.date(year, month, calendar.monthrange(year, month)[1]),
            )
        day = datetime.date.fromisoformat(text)
    except ValueError:
        raise QuerySyntaxError(KEY_INVALID_DATE, "date") from None
    return day, day


def _day(value: datetime.date) -> str:
    return value.isoformat()


def _date_bounds(value: str) -> tuple[str | None, str | None]:
    one_day = datetime.timedelta(days=1)
    try:
        if value.startswith(">"):
            _, last = _period(value[1:])
            return _day(last + one_day), None
        if value.startswith("<"):
            first, _ = _period(value[1:])
            return None, _day(first - one_day) + _END_OF_DAY
    except OverflowError:
        raise QuerySyntaxError(KEY_INVALID_DATE, "date") from None
    if ".." in value:
        low, _, high = value.partition("..")
        first, _ = _period(low)
        _, last = _period(high)
        if first > last:
            raise QuerySyntaxError(KEY_INVALID_DATE, "date")
        return _day(first), _day(last) + _END_OF_DAY
    first, last = _period(value)
    return _day(first), _day(last) + _END_OF_DAY


def _merge_dates(values: list[str]) -> tuple[str | None, str | None]:
    """Several ``date:`` operators intersect."""
    date_from: str | None = None
    date_to: str | None = None
    for value in values:
        low, high = _date_bounds(value)
        if low is not None and (date_from is None or low > date_from):
            date_from = low
        if high is not None and (date_to is None or high < date_to):
            date_to = high
    return date_from, date_to
