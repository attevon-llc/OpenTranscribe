"""The reads ``verify`` makes to check a built dataset in Postgres."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection

#: Tables whose rows carry the owner's ``organization_id`` stamp (checked by ``count_unstamped``).
STAMPED_TABLES = ("media_file", "speaker", "tag", "collection")

_UNSTAMPED = """
SELECT count(*) FROM "{table}" t
JOIN "user" u ON u.id = t.user_id
LEFT JOIN organization_membership om ON om.user_id = u.id
WHERE u.email ~ :re AND t.organization_id IS DISTINCT FROM om.organization_id
"""


def dataset_file_uuids(conn: Connection, email_pattern: str) -> set[str]:
    """The uuids of every file owned by an account whose email matches ``email_pattern``."""
    rows = conn.execute(
        text(
            'SELECT mf.uuid FROM media_file mf JOIN "user" u ON u.id = mf.user_id '
            "WHERE u.email ~ :re"
        ),
        {"re": email_pattern},
    )
    return {str(u) for (u,) in rows}


def count_unstamped(conn: Connection, table: str, email_pattern: str) -> int:
    """Rows of ``table`` whose organization differs from their owner's membership."""
    if table not in STAMPED_TABLES:
        raise ValueError(f"{table!r} is not a stamped table: {STAMPED_TABLES}")
    return int(
        conn.execute(text(_UNSTAMPED.format(table=table)), {"re": email_pattern}).scalar_one()
    )
