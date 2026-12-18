"""The one statement the erasure store registry runs: count what a store still holds."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import table
from sqlalchemy import text
from sqlalchemy.orm import Session


def count_rows(db: Session, table_name: str, clause: str, binds: dict[str, Any]) -> int:
    """``count(*)`` of ``table_name`` where ``clause`` (a registry-authored fragment) holds.

    ``clause`` comes from the store registry (``stores_pg.PgStore.where``), never from a request;
    every value reaches the statement as a bind in ``binds``.
    """
    statement = select(func.count()).select_from(table(table_name)).where(text(clause))
    return int(db.execute(statement, binds).scalar_one() or 0)
