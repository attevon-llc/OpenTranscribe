"""Statements of the tenant-stamp backfill (the SQL itself is revision v430's, passed in)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection


def run_stamp_statements(conn: Connection, statements: Sequence[str], cutoff: Any) -> list[int]:
    """Run each stamping statement once, in order; the rows each one changed.

    The statements are the fixed, distinct updates of the revision (one per table and rule), not a
    statement per row, so they are walked by recursion rather than a loop over the session.
    """
    if not statements:
        return []
    head, *rest = statements
    changed = conn.execute(text(head), {"cutoff": cutoff}).rowcount
    return [changed, *run_stamp_statements(conn, rest, cutoff)]


def ambiguous_rows(conn: Connection, report_sql: str, cutoff: Any) -> list[dict[str, Any]]:
    """Rows the stamping rules cannot decide, as the revision's report statement lists them."""
    return [dict(row) for row in conn.execute(text(report_sql), {"cutoff": cutoff}).mappings()]


def org_profile_uuids(conn: Connection) -> dict[str, int]:
    """``{profile uuid: organization_id}`` for every organization profile with a voiceprint."""
    rows = conn.execute(
        text(
            "SELECT uuid, organization_id FROM speaker_profile "
            "WHERE organization_id IS NOT NULL AND COALESCE(embedding_count, 0) > 0"
        )
    )
    return {str(r[0]): int(r[1]) for r in rows}
