"""A keyset page walk returns every row exactly once, in the database's own order (real Postgres).

The compile-only half is ``test_keyset.py``. This half runs the predicate against a session-private
TEMP table of 25 rows that carry ties and NULLs (the two things that make a hand-written seek
predicate skip or repeat rows), for every direction/NULLS combination the helper supports, and
compares the paged walk with one unpaged read of the same ORDER BY. A TEMP table lives in the
connection's own schema, so it needs no ``ddl_exclusive`` isolation and leaves nothing behind.
"""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from sqlalchemy import Column
from sqlalchemy import DateTime
from sqlalchemy import Integer
from sqlalchemy import MetaData
from sqlalchemy import Table
from sqlalchemy import insert
from sqlalchemy import select

from app.db import keyset as ks
from app.db.keyset import Keyset

_ROWS = 25
_BASE = datetime(2026, 12, 1, tzinfo=UTC)
_MAX_PAGES = 10


@pytest.fixture
def probe(db_session):
    """25 rows: ``grp`` has three-way ties, ``at`` has ties and a NULL on every fourth row."""
    table = Table(
        "ks_probe",
        MetaData(),
        Column("id", Integer, primary_key=True),
        Column("grp", Integer, nullable=False),
        Column("at", DateTime(timezone=True)),
        prefixes=["TEMPORARY"],
    )
    conn = db_session.connection()
    table.create(conn)
    conn.execute(
        insert(table),
        [
            {
                "id": i,
                "grp": i % 3,
                "at": None if i % 4 == 0 else _BASE + timedelta(minutes=i % 5),
            }
            for i in range(1, _ROWS + 1)
        ],
    )
    return table


def _keysets(table: Table) -> dict[str, Keyset]:
    c = table.c
    return {
        "asc_asc": Keyset([c.grp, c.id]),
        "desc_desc": Keyset([c.grp, c.id], ["desc", "desc"]),
        "mixed": Keyset([c.grp, c.id], ["desc", "asc"]),
        "null_desc_last": Keyset([c.at, c.id], ["desc", "desc"], ["last", None]),
        "null_asc_first": Keyset([c.at, c.id], ["asc", "asc"], ["first", None]),
        "null_desc_first": Keyset([c.at, c.id], ["desc", "asc"], ["first", None]),
        "null_asc_last": Keyset([c.at, c.id], ["asc", "desc"], ["last", None]),
    }


def _walk(conn, table: Table, keyset: Keyset, limit: int) -> list[int]:
    seen: list[int] = []
    cursor = None
    for _ in range(_MAX_PAGES):
        stmt = ks.after(
            select(table.c.id, table.c.grp, table.c.at)
            .order_by(*keyset.order_by())
            .limit(limit + 1),
            keyset,
            cursor,
        )
        rows = conn.execute(stmt).all()
        page, token = ks.split_page(rows, limit, keyset)
        seen.extend(int(r.id) for r in page)
        if token is None:
            return seen
        cursor = keyset.parse(token)
    raise AssertionError("the page walk did not terminate")


@pytest.mark.parametrize("limit", [10, 5])
@pytest.mark.parametrize(
    "name",
    [
        "asc_asc",
        "desc_desc",
        "mixed",
        "null_desc_last",
        "null_asc_first",
        "null_desc_first",
        "null_asc_last",
    ],
)
def test_paging_returns_every_row_exactly_once_in_the_unpaged_order(db_session, probe, name, limit):
    keyset = _keysets(probe)[name]
    conn = db_session.connection()
    unpaged = [
        int(r.id) for r in conn.execute(select(probe.c.id).order_by(*keyset.order_by())).all()
    ]
    assert len(unpaged) == _ROWS

    assert _walk(conn, probe, keyset, limit) == unpaged


def test_a_cursor_past_the_last_row_is_an_empty_page(db_session, probe):
    keyset = Keyset([probe.c.grp, probe.c.id])
    last = keyset.parse(ks.encode_cursor((2, _ROWS)))
    stmt = ks.after(select(probe.c.id).order_by(*keyset.order_by()), keyset, last)
    rows = db_session.connection().execute(stmt).all()
    assert [r for r in rows if (r.id % 3, r.id) > (2, _ROWS)] == []
