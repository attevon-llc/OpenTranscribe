"""Postgres writer of the fast path: COPY in FK order, committed in bounded batches (plan 7.4).

Uses ``cursor.copy_expert`` of psycopg2 2.9 with ``COPY ... FROM STDIN`` in text format
(https://www.psycopg.org/docs/cursor.html#cursor.copy_expert; PostgreSQL COPY text format:
https://www.postgresql.org/docs/17/sql-copy.html). Indexes stay in place, as on a live system.
Raw SQL is allowed here: this is the dataset script's own writer module.
"""

from __future__ import annotations

import io
import json
import uuid
from collections.abc import Iterable
from contextlib import closing
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.scripts.scale_dataset.clone_file import Row
from app.scripts.scale_dataset.tables import COPY_COLUMNS
from app.scripts.scale_dataset.tables import FK_ORDER

COMMIT_ROWS = 50_000
_ESCAPES = str.maketrans({"\\": "\\\\", "\t": "\\t", "\n": "\\n", "\r": "\\r"})


def encode_value(v: Any) -> str:
    r"""One value in COPY text format (``\N`` is NULL; backslash, tab and newlines escaped)."""
    if v is None:
        return "\\N"
    if isinstance(v, bool):
        return "t" if v else "f"
    if isinstance(v, datetime):
        return v.isoformat(sep=" ")
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, dict | list):
        return json.dumps(v, separators=(",", ":")).translate(_ESCAPES)
    if isinstance(v, float):
        return repr(v)
    return str(v).translate(_ESCAPES)


def encode_rows(rows: Iterable[Row]) -> str:
    """Rows as one COPY text payload."""
    return "".join("\t".join(map(encode_value, r)) + "\n" for r in rows)


def copy_statement(table: str) -> str:
    """The ``COPY`` statement for ``table`` with its explicit column list."""
    cols = ", ".join(f'"{c}"' for c in COPY_COLUMNS[table])
    return f'COPY "{table}" ({cols}) FROM STDIN WITH (FORMAT text)'


class PgWriter:
    """Buffers rows and writes them parents-first, committing once ``COMMIT_ROWS`` are pending."""

    def __init__(self, engine: Engine) -> None:
        """Open one DBAPI connection on ``engine`` for the whole build."""
        self._conn = engine.raw_connection()  # the DBAPI connection, for COPY
        self._pending: dict[str, list[Row]] = {}
        self._rows = 0
        self.written: dict[str, int] = {}

    def add(self, rows: dict[str, list[Row]], force: bool = False) -> None:
        """Queue rows; flush when a commit's worth is waiting (or when ``force``)."""
        for table, items in rows.items():
            self._pending.setdefault(table, []).extend(items)
            self._rows += len(items)
        if force or self._rows >= COMMIT_ROWS:
            self.flush()

    def flush(self) -> None:
        """COPY every pending table in FK order and commit; roll back and re-raise on failure."""
        try:
            with closing(self._conn.cursor()) as cur:
                for table in FK_ORDER:
                    items = self._pending.get(table)
                    if items:
                        cur.copy_expert(copy_statement(table), io.StringIO(encode_rows(items)))
                        self.written[table] = self.written.get(table, 0) + len(items)
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise
        finally:
            self._pending.clear()
            self._rows = 0

    def close(self) -> None:
        """Flush what is left and release the connection."""
        try:
            self.flush()
        finally:
            self._conn.close()


def analyze(engine: Engine, tables: Iterable[str]) -> None:
    """``ANALYZE`` the tables the build wrote (outside a transaction block, as it requires)."""
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        for table in tables:
            conn.execute(text(f'ANALYZE "{table}"'))
