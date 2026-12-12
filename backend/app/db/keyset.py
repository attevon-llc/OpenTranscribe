"""Keyset (seek) paging: the ORDER BY, the WHERE of "the rows after this one", and the cursor.

``OFFSET`` makes the server compute and discard every skipped row ("The rows skipped by an OFFSET
clause still have to be computed inside the server; therefore a large OFFSET might be
inefficient", PostgreSQL 17 docs, LIMIT and OFFSET). A keyset page instead asks for the rows that
sort strictly after the last row of the previous page, which an index on the sort keys answers as
a range scan.

One :class:`Keyset` describes a sort once and derives both halves from it, so the ORDER BY and
the predicate cannot disagree::

    ks = Keyset([Row.created_at, Row.id], ["desc", "desc"])
    stmt = after(select(Row).order_by(*ks.order_by()).limit(n), ks, ks.parse(token))
    rows = db.execute(stmt).scalars().all()
    more = next_cursor(rows, n, ks)

Predicate rules:

* All keys non-null and in the same direction: one row comparison, ``(a, b) > (x, y)``, which a
  B-tree index on ``(a, b)`` serves as an index qual (PostgreSQL 17 docs, functions-comparisons,
  row constructor comparison: "the row elements are compared left-to-right").
* Mixed directions or a nullable key: the expanded form, ``a < x OR (a = x AND b > y)``, with an
  explicit NULL branch per nullable key, AND-ed with the redundant range ``a <= x`` on the first
  key whenever that range is exact (see :func:`_leading_bound`), so the index scan starts at the
  cursor instead of filtering every row before it. A row comparison has one operator and yields NULL on a
  NULL element, so it cannot express either case. Declare a nullable key's position
  (``"first"``/``"last"``) and build the index with the same ``NULLS`` clause, or the planner
  cannot match the ORDER BY to it.

The last key must make the order total (normally the primary key); otherwise rows tied on every
key are skipped or repeated between pages.

The cursor is ``urlsafe_b64(version byte + JSON list of the last row's key values)``. It is not
signed: its values only ever reach the statement as bound parameters, so a forged cursor can only
start a page somewhere else in the caller's own, already authorized, result set. A cursor that
this module did not make, or made for another version, raises :class:`InvalidCursorError`
(a ``ValueError`` the API layer maps to 422).

Docs: https://www.postgresql.org/docs/17/queries-limit.html,
https://www.postgresql.org/docs/17/functions-comparisons.html#ROW-WISE-COMPARISON,
https://docs.sqlalchemy.org/en/20/core/sqlelement.html#sqlalchemy.sql.expression.tuple_
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Callable
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from datetime import datetime
from typing import Any
from typing import Literal
from typing import cast
from uuid import UUID

from sqlalchemy import ColumnElement
from sqlalchemy import Select
from sqlalchemy import and_
from sqlalchemy import bindparam
from sqlalchemy import false
from sqlalchemy import or_
from sqlalchemy import tuple_
from sqlalchemy.orm import QueryableAttribute

Direction = Literal["asc", "desc"]
NullsPosition = Literal["first", "last"]

CURSOR_VERSION = 1
PAGE_LIMIT_DEFAULT = 50
PAGE_LIMIT_MAX = 100


class InvalidCursorError(ValueError):
    """The cursor is not one this module made for this sort."""


def _json_default(value: object) -> str:
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    raise TypeError(f"cursor value of type {type(value).__name__} is not encodable")


def encode_cursor(values: Sequence[Any]) -> str:
    """The opaque token that continues after a row whose key values are ``values``."""
    if not values:
        raise ValueError("a cursor needs at least one key value")
    body = json.dumps(list(values), separators=(",", ":"), default=_json_default).encode()
    return base64.urlsafe_b64encode(bytes([CURSOR_VERSION]) + body).decode().rstrip("=")


def decode_cursor(token: str) -> tuple[Any, ...]:
    """The raw (JSON-typed) key values inside ``token``; :class:`InvalidCursorError` if foreign."""
    try:
        raw = base64.b64decode(token + "=" * (-len(token) % 4), altchars=b"-_", validate=True)
        if not raw or raw[0] != CURSOR_VERSION:
            raise InvalidCursorError("unsupported cursor version")
        values = json.loads(raw[1:].decode())
    except InvalidCursorError:
        raise
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise InvalidCursorError("invalid cursor") from exc
    scalar = (int, float, str, bool, type(None))
    if not isinstance(values, list) or not values or not all(isinstance(v, scalar) for v in values):
        raise InvalidCursorError("invalid cursor")
    return tuple(values)


def _coerce(value: Any, column: ColumnElement[Any], nullable: bool) -> Any:
    """``value`` as the python type of ``column`` (JSON has no datetime or UUID)."""
    if value is None:
        if not nullable:
            raise InvalidCursorError("invalid cursor")
        return None
    try:
        python_type = column.type.python_type
    except NotImplementedError:
        return value
    try:
        if python_type is bool:
            ok = isinstance(value, bool)
        elif python_type is int:
            ok = isinstance(value, int) and not isinstance(value, bool)
        elif python_type is float:
            ok = isinstance(value, int | float) and not isinstance(value, bool)
        elif python_type is str:
            ok = isinstance(value, str)
        elif python_type is datetime:
            return datetime.fromisoformat(value)
        elif python_type is date:
            return date.fromisoformat(value)
        elif python_type is UUID:
            return UUID(value)
        else:
            return value
    except (TypeError, ValueError, AttributeError) as exc:
        raise InvalidCursorError("invalid cursor") from exc
    if not ok:
        raise InvalidCursorError("invalid cursor")
    return value


@dataclass(frozen=True)
class Keyset:
    """A sort: its key columns, their directions, and where a nullable key's NULLs sort.

    Args:
        columns: The sort keys in order, the last one unique. Each needs a ``key`` (a mapped
            attribute, a ``Column`` or a labelled expression) because a row's values are read
            back by that name; a mapped attribute is stored as its column expression.
        directions: ``"asc"`` or ``"desc"`` per key (default all ascending).
        nulls: per key ``None`` for a NOT NULL key, or ``"first"``/``"last"`` for a nullable one
            (default all ``None``).
    """

    columns: tuple[ColumnElement[Any], ...]
    directions: tuple[Direction, ...]
    nulls: tuple[NullsPosition | None, ...]
    names: tuple[str, ...]

    def __init__(
        self,
        columns: Sequence[ColumnElement[Any] | QueryableAttribute[Any]],
        directions: Sequence[Direction] | None = None,
        nulls: Sequence[NullsPosition | None] | None = None,
    ) -> None:
        """Validate and freeze the sort description (see the class docstring for the arguments)."""
        size = len(columns)
        dirs = tuple(directions) if directions is not None else ("asc",) * size
        null_positions = tuple(nulls) if nulls is not None else (None,) * size
        if size == 0 or len(dirs) != size or len(null_positions) != size:
            raise ValueError("columns, directions and nulls must be the same non-zero length")
        if any(d not in ("asc", "desc") for d in dirs):
            raise ValueError("a direction is 'asc' or 'desc'")
        if any(n not in (None, "first", "last") for n in null_positions):
            raise ValueError("nulls is None, 'first' or 'last'")
        # The name is the mapped attribute's (what a loaded entity carries), read before a
        # mapped attribute is reduced to the column expression it stands for.
        names = tuple(getattr(column, "key", None) for column in columns)
        if not all(isinstance(n, str) and n.isidentifier() for n in names):
            raise ValueError("every key column needs a name (label expressions)")
        expressions = tuple(
            c.expression if isinstance(c, QueryableAttribute) else c for c in columns
        )
        object.__setattr__(self, "columns", expressions)
        object.__setattr__(self, "directions", dirs)
        object.__setattr__(self, "nulls", null_positions)
        object.__setattr__(self, "names", names)

    def order_by(self) -> list[ColumnElement[Any]]:
        """The ORDER BY terms, with explicit NULLS placement for each nullable key."""
        terms: list[ColumnElement[Any]] = []
        for column, direction, nulls in zip(self.columns, self.directions, self.nulls, strict=True):
            term = column.asc() if direction == "asc" else column.desc()
            if nulls == "first":
                term = term.nulls_first()
            elif nulls == "last":
                term = term.nulls_last()
            terms.append(term)
        return terms

    def values_of(self, row: Any) -> tuple[Any, ...]:
        """The key values of a result row or entity, in key order."""
        return tuple(getattr(row, name) for name in self.names)

    def parse(self, token: str | None) -> tuple[Any, ...] | None:
        """A request's cursor as typed key values; ``None``/``""`` is the first page."""
        if not token:
            return None
        values = decode_cursor(token)
        if len(values) != len(self.columns):
            raise InvalidCursorError("invalid cursor")
        return tuple(
            _coerce(v, column, nulls is not None)
            for v, column, nulls in zip(values, self.columns, self.nulls, strict=True)
        )

    def predicate(self, cursor: Sequence[Any]) -> ColumnElement[bool]:
        """The rows that sort strictly after the row whose key values are ``cursor``."""
        if len(cursor) != len(self.columns):
            raise InvalidCursorError("invalid cursor")
        binds = [
            None
            if value is None
            else bindparam(f"ks_{name}", value, type_=column.type, unique=True)
            for name, column, value in zip(self.names, self.columns, cursor, strict=True)
        ]
        if len(set(self.directions)) == 1 and all(n is None for n in self.nulls):
            return self._row_comparison(binds)
        return self._expanded(binds)

    def _row_comparison(self, binds: list[Any]) -> ColumnElement[bool]:
        if any(bind is None for bind in binds):
            raise InvalidCursorError("invalid cursor")
        descending = self.directions[0] == "desc"
        if len(binds) == 1:
            column, bind = self.columns[0], binds[0]
            return cast("ColumnElement[bool]", column < bind if descending else column > bind)
        left, right = tuple_(*self.columns), tuple_(*binds)
        return left < right if descending else left > right

    def _expanded(self, binds: list[Any]) -> ColumnElement[bool]:
        alternatives: list[ColumnElement[bool]] = []
        equal: list[ColumnElement[bool]] = []
        for column, direction, nulls, bind in zip(
            self.columns, self.directions, self.nulls, binds, strict=True
        ):
            if bind is None and nulls is None:
                raise InvalidCursorError("invalid cursor")
            strictly_after = _strictly_after(column, direction, nulls, bind)
            if strictly_after is not None:
                alternatives.append(and_(*equal, strictly_after))
            equal.append(column.is_(None) if bind is None else column == bind)
        if not alternatives:
            return false()
        expanded = or_(*alternatives)
        bound = _leading_bound(self.columns[0], self.directions[0], self.nulls[0], binds[0])
        return expanded if bound is None or len(alternatives) < 2 else and_(bound, expanded)


def _strictly_after(
    column: ColumnElement[Any], direction: Direction, nulls: NullsPosition | None, bind: Any
) -> ColumnElement[bool] | None:
    """This key alone sorts after the cursor's value; ``None`` when nothing can."""
    if bind is None:
        # After a NULL: everything non-null if NULLs lead, nothing if they trail.
        return column.is_not(None) if nulls == "first" else None
    beyond = column > bind if direction == "asc" else column < bind
    return or_(beyond, column.is_(None)) if nulls == "last" else beyond


def _leading_bound(
    column: ColumnElement[Any], direction: Direction, nulls: NullsPosition | None, bind: Any
) -> ColumnElement[bool] | None:
    """A redundant, index-searchable range on the first key that the expanded form implies.

    ``a < x OR (a = x AND b > y)`` is not an index condition, so without this the scan starts at
    the beginning of the index range and filters every row before the cursor, as an ``OFFSET``
    would. ``a <= x AND (...)`` selects the same rows and lets the B-tree start at ``x``. It
    holds only when no NULL of the first key can follow a non-null cursor value (the key is NOT
    NULL or its NULLs sort first); otherwise ``None``.
    """
    if bind is None or nulls == "last":
        return None
    return cast("ColumnElement[bool]", column >= bind if direction == "asc" else column <= bind)


def after(stmt: Select[Any], keyset: Keyset, cursor: Sequence[Any] | None) -> Select[Any]:
    """``stmt`` restricted to the rows after ``cursor`` (typed values from :meth:`Keyset.parse`)."""
    return stmt if cursor is None else stmt.where(keyset.predicate(cursor))


def next_cursor(rows: Sequence[Any], limit: int, keyset: Keyset) -> str | None:
    """The cursor after a page, or ``None`` when the page was short (the last one)."""
    if limit < 1:
        raise ValueError("limit must be at least 1")
    return encode_cursor(keyset.values_of(rows[-1])) if len(rows) >= limit else None


def split_page(
    rows: Sequence[Any],
    limit: int,
    keyset: Keyset,
    *,
    values: Callable[[Any], Sequence[Any]] | None = None,
) -> tuple[list[Any], str | None]:
    """A page read with ``LIMIT limit + 1``: its first ``limit`` rows, and the cursor after them.

    The one extra row says whether another page exists, so a list whose length is a multiple of
    ``limit`` never hands out a cursor to an empty page. ``None`` means this was the last page.
    ``values`` reads a row's key values when a key is an expression the row does not carry as an
    attribute (default :meth:`Keyset.values_of`); it must compute exactly what the SQL sorts on.
    """
    if limit < 1:
        raise ValueError("limit must be at least 1")
    page = list(rows[:limit])
    if len(rows) <= limit:
        return page, None
    return page, encode_cursor((values or keyset.values_of)(page[-1]))


def clamp_limit(
    limit: int | None, *, default: int = PAGE_LIMIT_DEFAULT, maximum: int = PAGE_LIMIT_MAX
) -> int:
    """A page size between 1 and ``maximum`` (``default`` when unset)."""
    return default if limit is None else max(1, min(maximum, limit))


def decode_id_cursor(token: str | None) -> int | None:
    """The id to continue after for a single-integer-key list; ``None`` is the first page."""
    if not token:
        return None
    values = decode_cursor(token)
    value = values[0]
    if len(values) != 1 or isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise InvalidCursorError("invalid cursor")
    return value


def next_id_cursor(ids: Sequence[int], limit: int) -> str | None:
    """The cursor after a page of ``ids`` (in list order), or ``None`` on a short page."""
    if limit < 1:
        raise ValueError("limit must be at least 1")
    return encode_cursor((ids[-1],)) if len(ids) >= limit else None
