"""SQL over the privacy export jobs (v499, issues #1132, #796).

The repository layer for ``privacy_export``: helpers never commit. A repeated request for the same
person, scope, profile and organization collapses onto the one active job through
``INSERT ... ON CONFLICT DO NOTHING`` on the partial unique index ``uq_privacy_export_active``
(SQLAlchemy docs, PostgreSQL dialect, "INSERT...ON CONFLICT (Upsert)": ``index_elements`` plus
``index_where`` name a partial index). Status moves are conditional ``UPDATE``s. Plans are pinned by
``tests/unit/privacy/test_privacy_rights_query_plans.py``.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import datetime
from typing import TYPE_CHECKING
from typing import Any

from sqlalchemy import Row
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import text
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.models.privacy_export import ACTIVE_EXPORT_STATUSES
from app.models.privacy_export import ACTIVE_PREDICATE
from app.models.privacy_export import PrivacyExport
from app.utils.uuid7 import uuid7

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

_E = PrivacyExport


def insert_or_get_active(
    db: Session,
    *,
    user_id: int,
    scope: str,
    organization_id: int | None = None,
    speaker_profile_id: int | None = None,
    requested_by_user_id: int | None = None,
) -> tuple[PrivacyExport, bool]:
    """The active export of this person/scope/profile/organization, created when none exists.

    Returns ``(row, created)``. A concurrent request that loses the race reads the winner's row.
    """
    inserted = db.execute(
        pg_insert(_E)
        .values(
            uuid=uuid7(),
            user_id=user_id,
            scope=scope,
            organization_id=organization_id,
            speaker_profile_id=speaker_profile_id,
            requested_by_user_id=requested_by_user_id,
            status="pending",
            counts={},
        )
        .on_conflict_do_nothing(
            index_elements=[
                _E.user_id,
                _E.scope,
                func.coalesce(_E.speaker_profile_id, 0),
                func.coalesce(_E.organization_id, 0),
            ],
            index_where=text(ACTIVE_PREDICATE),
        )
        .returning(_E.id)
    ).scalar_one_or_none()
    if inserted is not None:
        return db.execute(select(_E).where(_E.id == inserted)).scalar_one(), True
    existing = db.execute(
        select(_E).where(
            _E.user_id == user_id,
            _E.scope == scope,
            func.coalesce(_E.speaker_profile_id, 0) == (speaker_profile_id or 0),
            func.coalesce(_E.organization_id, 0) == (organization_id or 0),
            _E.status.in_(ACTIVE_EXPORT_STATUSES),
        )
    ).scalar_one()
    return existing, False


def get_for_owner(db: Session, export_uuid: uuid_pkg.UUID, user_id: int) -> PrivacyExport | None:
    """One export of ``user_id`` by uuid (unique ``uuid`` index); None for anyone else's."""
    return db.execute(
        select(_E).where(_E.uuid == export_uuid, _E.user_id == user_id)
    ).scalar_one_or_none()


def get_by_uuid(db: Session, export_uuid: uuid_pkg.UUID) -> PrivacyExport | None:
    """One export by uuid, any owner (an administrator's link from a request)."""
    return db.execute(select(_E).where(_E.uuid == export_uuid)).scalar_one_or_none()


def page_for_owner(
    db: Session, user_id: int, after_id: int | None, limit: int
) -> list[PrivacyExport]:
    """A page of one person's exports, newest first (``ix_privacy_export_user_id``)."""
    stmt = select(_E).where(_E.user_id == user_id)
    if after_id is not None:
        stmt = stmt.where(_E.id < after_id)
    return list(db.execute(stmt.order_by(_E.id.desc()).limit(limit)).scalars())


def _move(db: Session, export_id: int, from_statuses: tuple[str, ...], **values: Any) -> bool:
    result = db.execute(
        update(_E)
        .where(_E.id == export_id, _E.status.in_(from_statuses))
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    return bool(getattr(result, "rowcount", 0))


def mark_running(db: Session, export_id: int) -> bool:
    """``pending`` -> ``running`` (a retry of a running job keeps it running); False otherwise."""
    return _move(
        db,
        export_id,
        ACTIVE_EXPORT_STATUSES,
        status="running",
        started_at=func.coalesce(_E.started_at, func.now()),
    )


def mark_ready(
    db: Session,
    export_id: int,
    *,
    object_key: str,
    size_bytes: int,
    sha256: str,
    counts: dict[str, int],
    expires_at: datetime,
) -> bool:
    """``running`` -> ``ready`` with the archive's key, size, digest, counts and expiry."""
    return _move(
        db,
        export_id,
        ("running",),
        status="ready",
        object_key=object_key,
        size_bytes=size_bytes,
        sha256=sha256,
        counts=counts,
        expires_at=expires_at,
        finished_at=func.now(),
    )


def mark_failed(db: Session, export_id: int, error_code: str) -> bool:
    """``pending``/``running`` -> ``failed`` with a short code (never an exception's text)."""
    return _move(
        db,
        export_id,
        ACTIVE_EXPORT_STATUSES,
        status="failed",
        error_code=error_code[:64],
        finished_at=func.now(),
    )


def mark_failed_batch(db: Session, export_ids: list[int], error_code: str) -> int:
    """:func:`mark_failed` for many jobs in one statement (the retention sweep); returns the count."""
    if not export_ids:
        return 0
    result = db.execute(
        update(_E)
        .where(_E.id.in_(export_ids), _E.status.in_(ACTIVE_EXPORT_STATUSES))
        .values(status="failed", error_code=error_code[:64], finished_at=func.now())
        .execution_options(synchronize_session=False)
    )
    return int(getattr(result, "rowcount", 0) or 0)


def mark_expired_batch(db: Session, export_ids: list[int]) -> int:
    """``ready`` -> ``expired`` for the jobs whose archive object is gone, in one statement."""
    if not export_ids:
        return 0
    result = db.execute(
        update(_E)
        .where(_E.id.in_(export_ids), _E.status == "ready")
        .values(status="expired")
        .execution_options(synchronize_session=False)
    )
    return int(getattr(result, "rowcount", 0) or 0)


def due_expiry_batch(db: Session, now: datetime, limit: int) -> list[Row[Any]]:
    """``(id, object_key)`` of ready archives past expiry (``ix_privacy_export_due``)."""
    return list(
        db.execute(
            select(_E.id, _E.object_key)
            .where(_E.status == "ready", _E.expires_at < now)
            .order_by(_E.expires_at, _E.id)
            .limit(limit)
        ).all()
    )


def stale_running_batch(db: Session, cutoff: datetime, limit: int) -> list[int]:
    """Ids of pending/running jobs created before ``cutoff`` (``ix_privacy_export_stale``)."""
    return list(
        db.execute(
            select(_E.id)
            .where(_E.status.in_(ACTIVE_EXPORT_STATUSES), _E.created_at < cutoff)
            .order_by(_E.created_at, _E.id)
            .limit(limit)
        ).scalars()
    )
