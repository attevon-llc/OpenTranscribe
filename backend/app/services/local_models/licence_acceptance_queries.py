"""Every SQL statement over ``model_licence_acceptance`` (v481); nothing else touches the table."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

#: ``(column, SQL type)`` in the order of the ``unnest`` below.
_COLUMNS: tuple[tuple[str, str], ...] = (
    ("uuid", "uuid"),
    ("model_id", "text"),
    ("licence_id", "text"),
    ("licence_sha256", "text"),
    ("accepted_at", "timestamptz"),
    ("accepted_by_kind", "text"),
    ("accepted_by_user_uuid", "uuid"),
    ("accepted_by_os_user", "text"),
    ("accepted_by_host", "text"),
    ("method", "text"),
    ("tool_version", "text"),
    ("line_sha256", "text"),
)
_INSERT_NEW = text(
    "INSERT INTO model_licence_acceptance (uuid, model_id, licence_id, licence_sha256, "
    "accepted_at, accepted_by_kind, accepted_by_user_uuid, accepted_by_os_user, "
    "accepted_by_host, method, tool_version, line_sha256) "
    "SELECT * FROM unnest(CAST(:uuid AS uuid[]), CAST(:model_id AS text[]), "
    "CAST(:licence_id AS text[]), CAST(:licence_sha256 AS text[]), "
    "CAST(:accepted_at AS timestamptz[]), CAST(:accepted_by_kind AS text[]), "
    "CAST(:accepted_by_user_uuid AS uuid[]), CAST(:accepted_by_os_user AS text[]), "
    "CAST(:accepted_by_host AS text[]), CAST(:method AS text[]), "
    "CAST(:tool_version AS text[]), CAST(:line_sha256 AS text[])) "
    "ON CONFLICT (line_sha256) DO NOTHING RETURNING line_sha256"
)


def insert_new(db: Session, rows: list[dict[str, object]]) -> set[str]:
    """Insert the acceptances in ONE statement; return the ``line_sha256`` of each new one.

    The rows travel as one array per column (``unnest``), so the statement is the same for one
    line or ten thousand. A line imported before conflicts on ``line_sha256`` and is skipped.
    """
    if not rows:
        return set()
    params = {name: [row[name] for row in rows] for name, _ in _COLUMNS}
    return {str(sha) for sha in db.execute(_INSERT_NEW, params).scalars()}


def is_accepted(db: Session, model_id: str, licence_sha256: str) -> bool:
    """Whether any row accepts this licence version of this model (index lookup, LIMIT 1)."""
    return (
        db.execute(
            text(
                "SELECT 1 FROM model_licence_acceptance "
                "WHERE model_id = :model_id AND licence_sha256 = :sha LIMIT 1"
            ),
            {"model_id": model_id, "sha": licence_sha256},
        ).first()
        is not None
    )


def accepted_versions(db: Session, model_ids: list[str]) -> set[tuple[str, str]]:
    """``(model_id, licence_sha256)`` of every acceptance of the models, in one query."""
    if not model_ids:
        return set()
    rows = db.execute(
        text(
            "SELECT DISTINCT model_id, licence_sha256 FROM model_licence_acceptance "
            "WHERE model_id = ANY(:ids)"
        ),
        {"ids": model_ids},
    )
    return {(str(r[0]), str(r[1])) for r in rows}
