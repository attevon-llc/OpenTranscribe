"""Every SQL statement over ``model_licence_acceptance`` (v481); nothing else touches the table."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session


def insert_if_new(db: Session, params: dict[str, object]) -> bool:
    """Insert one acceptance; ``False`` when that exact line was imported before."""
    row = db.execute(
        text(
            "INSERT INTO model_licence_acceptance (uuid, model_id, licence_id, licence_sha256, "
            "accepted_at, accepted_by_kind, accepted_by_user_uuid, accepted_by_os_user, "
            "accepted_by_host, method, tool_version, line_sha256) "
            "VALUES (:uuid, :model_id, :licence_id, :licence_sha256, :accepted_at, "
            ":accepted_by_kind, :accepted_by_user_uuid, :accepted_by_os_user, :accepted_by_host, "
            ":method, :tool_version, :line_sha256) "
            "ON CONFLICT (line_sha256) DO NOTHING RETURNING id"
        ),
        params,
    ).first()
    return row is not None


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
