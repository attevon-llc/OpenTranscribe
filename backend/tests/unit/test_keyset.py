"""The keyset helper: the SQL it compiles to, and the cursor it mints (pure, no database).

Statements are compiled with the PostgreSQL dialect and compared as text, because the predicate
shape is the contract: a row comparison is an index qual, the expanded form is what handles mixed
directions and NULLs. The rows-exactly-once proof against a real table is
``tests/integration/test_keyset_paging_db.py``.
"""

from __future__ import annotations

import base64
import json
import uuid
from datetime import UTC
from datetime import datetime

import pytest
from sqlalchemy import Column
from sqlalchemy import DateTime
from sqlalchemy import Integer
from sqlalchemy import MetaData
from sqlalchemy import String
from sqlalchemy import Table
from sqlalchemy import Uuid
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.db import keyset as ks
from app.db.keyset import InvalidCursorError
from app.db.keyset import Keyset

pytestmark = pytest.mark.unit

T = Table(
    "t",
    MetaData(),
    Column("a", Integer),
    Column("b", Integer),
    Column("at", DateTime(timezone=True)),
    Column("name", String),
    Column("ref", Uuid),
)
A, B, AT, NAME, REF = T.c.a, T.c.b, T.c.at, T.c.name, T.c.ref


def _where(keyset: Keyset, cursor: tuple) -> str:
    stmt = ks.after(select(T.c.a), keyset, cursor)
    return str(stmt.compile(dialect=postgresql.dialect())).split("WHERE ", 1)[1]


def _order(keyset: Keyset) -> str:
    stmt = select(T.c.a).order_by(*keyset.order_by())
    return str(stmt.compile(dialect=postgresql.dialect())).split("ORDER BY ", 1)[1]


# --- the predicate -------------------------------------------------------------------------


def test_equal_directions_on_non_null_keys_are_one_row_comparison():
    assert _where(Keyset([A, B]), (1, 2)) == "(t.a, t.b) > (%(ks_a_1)s, %(ks_b_1)s)"
    assert _where(Keyset([A, B], ["desc", "desc"]), (1, 2)) == (
        "(t.a, t.b) < (%(ks_a_1)s, %(ks_b_1)s)"
    )


def test_a_single_key_is_a_plain_comparison():
    assert _where(Keyset([A], ["desc"]), (7,)) == "t.a < %(ks_a_1)s"


def test_mixed_directions_use_the_expanded_form():
    sql = _where(Keyset([A, B], ["desc", "asc"]), (1, 2))
    assert sql == (
        "t.a <= %(ks_a_1)s AND (t.a < %(ks_a_1)s OR t.a = %(ks_a_1)s AND t.b > %(ks_b_1)s)"
    )
    assert "(t.a, t.b)" not in sql


def test_the_expanded_form_carries_a_searchable_range_on_the_first_key_only_when_it_is_exact():
    # NOT NULL first key, or NULLs sorted first: no NULL can follow a non-null cursor value.
    assert _where(Keyset([A, B], ["asc", "desc"]), (1, 2)).startswith("t.a >= %(ks_a_1)s AND (")
    nulls_first = Keyset([AT, A], ["desc", "desc"], ["first", None])
    assert _where(nulls_first, (datetime(2026, 1, 1, tzinfo=UTC), 5)).startswith(
        "t.at <= %(ks_at_1)s AND ("
    )
    # NULLs sorted last do follow a non-null value, and after a NULL there is no range.
    nulls_last = Keyset([AT, A], ["desc", "desc"], ["last", None])
    assert " AND (" not in _where(nulls_last, (datetime(2026, 1, 1, tzinfo=UTC), 5))
    assert "<=" not in _where(nulls_first, (None, 5))


def test_a_nullable_desc_nulls_last_key_has_an_is_null_branch():
    keyset = Keyset([AT, A], ["desc", "desc"], ["last", None])
    assert _where(keyset, (datetime(2026, 1, 1, tzinfo=UTC), 5)) == (
        "t.at < %(ks_at_1)s OR t.at IS NULL OR t.at = %(ks_at_1)s AND t.a < %(ks_a_1)s"
    )


def test_after_a_null_in_a_nulls_last_key_only_the_tiebreak_remains():
    keyset = Keyset([AT, A], ["desc", "desc"], ["last", None])
    assert _where(keyset, (None, 5)) == "t.at IS NULL AND t.a < %(ks_a_1)s"


def test_after_a_null_in_a_nulls_first_key_every_non_null_row_follows():
    keyset = Keyset([AT, A], ["asc", "asc"], ["first", None])
    assert _where(keyset, (None, 5)) == ("t.at IS NOT NULL OR t.at IS NULL AND t.a > %(ks_a_1)s")


def test_a_non_null_value_in_a_nulls_first_key_has_no_null_branch():
    keyset = Keyset([AT, A], ["asc", "asc"], ["first", None])
    sql = _where(keyset, (datetime(2026, 1, 1, tzinfo=UTC), 5))
    assert sql == (
        "t.at >= %(ks_at_1)s AND (t.at > %(ks_at_1)s OR t.at = %(ks_at_1)s AND t.a > %(ks_a_1)s)"
    )


def test_no_cursor_leaves_the_statement_alone():
    stmt = select(T.c.a)
    assert ks.after(stmt, Keyset([A]), None) is stmt


def test_order_by_names_every_nulls_position():
    keyset = Keyset([AT, A, B], ["desc", "asc", "desc"], ["last", None, "first"])
    assert _order(keyset) == "t.at DESC NULLS LAST, t.a ASC, t.b DESC NULLS FIRST"


# --- construction --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        ([], None, None),
        ([A, B], ["asc"], None),
        ([A], ["sideways"], None),
        ([A], None, ["middle"]),
    ],
)
def test_a_malformed_keyset_is_refused(args):
    with pytest.raises(ValueError):
        Keyset(*args)


# --- the cursor ----------------------------------------------------------------------------


@pytest.mark.parametrize("values", [(1,), (42, "x"), (2**40, None, "é")])
def test_a_cursor_round_trips(values):
    assert ks.decode_cursor(ks.encode_cursor(values)) == values


def test_parse_restores_datetimes_and_uuids():
    when, ref = datetime(2026, 12, 12, 1, 2, 3, 456789, tzinfo=UTC), uuid.uuid4()
    keyset = Keyset([AT, REF], ["desc", "desc"])
    assert keyset.parse(ks.encode_cursor((when, ref))) == (when, ref)


def test_parse_of_no_cursor_is_the_first_page():
    assert Keyset([A]).parse(None) is None
    assert Keyset([A]).parse("") is None


@pytest.mark.parametrize("bad", ["!!", "AAAA", "e30", "MTIz", "aWQ6MQ"])
def test_a_foreign_or_malformed_token_is_refused(bad):
    with pytest.raises(InvalidCursorError):
        ks.decode_cursor(bad)


def test_a_tampered_cursor_is_refused():
    token = ks.encode_cursor((5,))
    body = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    for forged in (body[:-1], body + b"}", b"\x01[[1]]", b"\x01{}", b"\x01[]"):
        with pytest.raises(InvalidCursorError):
            ks.decode_cursor(base64.urlsafe_b64encode(forged).decode())


def test_a_version_mismatch_is_refused():
    token = base64.urlsafe_b64encode(bytes([ks.CURSOR_VERSION + 1]) + json.dumps([1]).encode())
    with pytest.raises(InvalidCursorError, match="version"):
        ks.decode_cursor(token.decode())


def test_invalid_cursor_is_a_value_error_so_the_api_can_map_it():
    assert issubclass(InvalidCursorError, ValueError)


@pytest.mark.parametrize(
    ("keyset", "values"),
    [
        (Keyset([A, B]), (1,)),  # wrong arity
        (Keyset([A]), ("one",)),  # wrong type
        (Keyset([A]), (True,)),  # JSON true is not an integer
        (Keyset([A]), (None,)),  # NULL in a NOT NULL key
        (Keyset([AT]), ("not-a-date",)),
        (Keyset([REF]), ("not-a-uuid",)),
    ],
)
def test_parse_refuses_a_cursor_that_does_not_fit_the_sort(keyset, values):
    with pytest.raises(InvalidCursorError):
        keyset.parse(ks.encode_cursor(values))


def test_parse_allows_null_only_in_a_nullable_key():
    keyset = Keyset([AT, A], ["desc", "desc"], ["last", None])
    assert keyset.parse(ks.encode_cursor((None, 3))) == (None, 3)


# --- next_cursor ---------------------------------------------------------------------------


class _Row:
    def __init__(self, a, b):
        self.a, self.b = a, b


def test_next_cursor_continues_after_the_last_row_of_a_full_page():
    keyset = Keyset([A, B])
    rows = [_Row(1, 1), _Row(1, 2), _Row(2, 7)]
    token = ks.next_cursor(rows, 3, keyset)
    assert token is not None
    assert ks.decode_cursor(token) == (2, 7)


def test_next_cursor_is_none_on_a_short_or_empty_page():
    keyset = Keyset([A, B])
    assert ks.next_cursor([_Row(1, 1), _Row(1, 2)], 3, keyset) is None
    assert ks.next_cursor([], 3, keyset) is None


def test_next_cursor_refuses_a_non_positive_limit():
    with pytest.raises(ValueError):
        ks.next_cursor([], 0, Keyset([A]))


# --- the single-id cursor the privacy lists use ---------------------------------------------


@pytest.mark.parametrize("last_id", [1, 42, 2**31 - 1])
def test_an_id_cursor_round_trips(last_id):
    assert ks.decode_id_cursor(ks.encode_cursor((last_id,))) == last_id


@pytest.mark.parametrize("values", [(0,), (-3,), ("x",), (True,), (1, 2)])
def test_an_id_cursor_refuses_anything_but_one_positive_integer(values):
    with pytest.raises(InvalidCursorError):
        ks.decode_id_cursor(ks.encode_cursor(values))


def test_no_id_cursor_is_the_first_page_and_limits_are_clamped():
    assert ks.decode_id_cursor(None) is None
    assert ks.decode_id_cursor("") is None
    assert [ks.clamp_limit(v) for v in (None, 0, 7, 1000)] == [50, 1, 7, 100]


def test_next_id_cursor_continues_after_the_last_row_of_a_full_page_only():
    assert ks.next_id_cursor([9, 8, 7], 3) == ks.encode_cursor((7,))
    assert ks.next_id_cursor([9, 8], 3) is None
    assert ks.next_id_cursor([], 3) is None


def test_split_page_hands_out_a_cursor_only_when_the_extra_row_exists():
    keyset = Keyset([A])
    rows = [type("R", (), {"a": i})() for i in range(1, 5)]
    page, cursor = ks.split_page(rows, 3, keyset)
    assert [r.a for r in page] == [1, 2, 3]
    assert cursor is not None and keyset.parse(cursor) == (3,)
    assert ks.split_page(rows[:3], 3, keyset) == (rows[:3], None)
    assert ks.split_page([], 3, keyset) == ([], None)
    with pytest.raises(ValueError):
        ks.split_page(rows, 0, keyset)


def test_split_page_reads_expression_keys_through_the_values_callable():
    keyset = Keyset([A.label("rank"), B])
    rows = [type("R", (), {"b": i, "score": 10 - i})() for i in range(1, 4)]
    _, cursor = ks.split_page(rows, 2, keyset, values=lambda r: (r.score, r.b))
    assert cursor is not None and ks.decode_cursor(cursor) == (8, 2)


def test_a_mapped_attribute_keeps_its_name_and_compiles_to_its_column():
    from app.models.media import MediaFile

    keyset = Keyset([MediaFile.deleted_at, MediaFile.id], ["desc", "desc"])
    assert keyset.names == ("deleted_at", "id")
    stmt = ks.after(select(MediaFile.id), keyset, (datetime(2026, 1, 1, tzinfo=UTC), 7))
    where = str(stmt.compile(dialect=postgresql.dialect())).split("WHERE ", 1)[1]
    assert where == "(media_file.deleted_at, media_file.id) < (%(ks_deleted_at_1)s, %(ks_id_1)s)"
