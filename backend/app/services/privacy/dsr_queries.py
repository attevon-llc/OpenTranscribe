"""SQL over the data subject request log (v499, issue #1132).

The repository layer for ``data_subject_request``: helpers never commit. Lists are keyset-paged
newest first; a status change is ONE conditional ``UPDATE ... RETURNING`` whose predicate names the
statuses it may leave, so two administrators acting at once cannot both win (the loser gets None).
Plans are pinned by ``tests/unit/privacy/test_privacy_rights_query_plans.py``.
"""

from __future__ import annotations

import uuid as uuid_pkg
from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING
from typing import Any

from sqlalchemy import delete
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.orm.attributes import set_committed_value

from app.models.data_subject_request import DSR_OPEN_STATUSES
from app.models.data_subject_request import DataSubjectRequest

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

_D = DataSubjectRequest


def insert_request(db: Session, **fields: Any) -> DataSubjectRequest:
    """Add one request (flushed, so ``id`` and ``uuid`` are set); the caller commits."""
    row = DataSubjectRequest(**fields)
    db.add(row)
    db.flush()
    return row


def get_request(
    db: Session,
    request_uuid: uuid_pkg.UUID,
    *,
    organization_id: int | None = None,
    subject_user_id: int | None = None,
) -> DataSubjectRequest | None:
    """A request by uuid, within a scope (unique ``uuid`` index); None outside it.

    ``organization_id`` limits to one organization (an org admin); ``subject_user_id`` to one
    subject (the person's own requests). Neither: any request (the platform administrator).
    """
    stmt = select(_D).where(_D.uuid == request_uuid)
    if organization_id is not None:
        stmt = stmt.where(_D.organization_id == organization_id)
    if subject_user_id is not None:
        stmt = stmt.where(_D.subject_user_id == subject_user_id)
    return db.execute(stmt).scalar_one_or_none()


def requests_page(
    db: Session,
    *,
    organization_id: int | None,
    status: str | None,
    kind: str | None,
    after_id: int | None,
    limit: int,
) -> list[DataSubjectRequest]:
    """A page of the log, newest first.

    ``organization_id`` None = every tenant. Index: ``ix_dsr_org_status_id`` with an organization,
    ``ix_dsr_status_id`` with a status, else the primary key.
    """
    stmt = select(_D)
    if organization_id is not None:
        stmt = stmt.where(_D.organization_id == organization_id)
    if status is not None:
        stmt = stmt.where(_D.status == status)
    if kind is not None:
        stmt = stmt.where(_D.kind == kind)
    if after_id is not None:
        stmt = stmt.where(_D.id < after_id)
    return list(db.execute(stmt.order_by(_D.id.desc()).limit(limit)).scalars())


def requests_for_subject_page(
    db: Session, subject_user_id: int, after_id: int | None, limit: int
) -> list[DataSubjectRequest]:
    """A page of one person's own requests, newest first (``ix_dsr_subject_id``)."""
    stmt = select(_D).where(_D.subject_user_id == subject_user_id)
    if after_id is not None:
        stmt = stmt.where(_D.id < after_id)
    return list(db.execute(stmt.order_by(_D.id.desc()).limit(limit)).scalars())


def overdue_page(
    db: Session,
    *,
    now: datetime,
    organization_id: int | None,
    after_id: int | None,
    limit: int,
) -> list[DataSubjectRequest]:
    """Open requests past their (extended) due date, newest first (``ix_dsr_open_due``).

    An extension only moves a date later, so an overdue request is also past ``due_at``: that
    range is the index condition and the extended date a filter on it.
    """
    stmt = select(_D).where(
        _D.status.in_(DSR_OPEN_STATUSES),
        _D.due_at < now,
        func.coalesce(_D.extended_due_at, _D.due_at) < now,
    )
    if organization_id is not None:
        stmt = stmt.where(_D.organization_id == organization_id)
    if after_id is not None:
        stmt = stmt.where(_D.id < after_id)
    return list(db.execute(stmt.order_by(_D.id.desc()).limit(limit)).scalars())


def transition(
    db: Session, request_id: int, *, from_statuses: Iterable[str], values: dict[str, Any]
) -> DataSubjectRequest | None:
    """Update a request only while its status is one of ``from_statuses`` (primary key).

    Returns the updated row, or None when it was not in one of those statuses (a lost race or
    a request already closed). ``updated_at`` is always stamped.
    """
    return db.execute(
        update(_D)
        .where(_D.id == request_id, _D.status.in_(list(from_statuses)))
        .values(**values, updated_at=func.now())
        .returning(_D)
        .execution_options(synchronize_session=False)
    ).scalar_one_or_none()


def transition_loaded(
    db: Session,
    request: DataSubjectRequest,
    *,
    from_statuses: Iterable[str],
    values: dict[str, Any],
) -> bool:
    """:func:`transition` for a request the caller holds; False when it was not moved.

    On success ``request`` carries ``values`` as its committed state: they are what the
    conditional ``UPDATE`` just wrote, so the instance must not be dirty with them (a plain
    assignment would make the next flush write them a second time, outside the
    ``from_statuses`` check).
    """
    row = transition(db, int(request.id), from_statuses=from_statuses, values=values)
    if row is None:
        return False
    for key, value in values.items():
        set_committed_value(request, key, value)
    return True


def expired_closed_batch(db: Session, now: datetime, limit: int) -> list[int]:
    """Ids of closed requests past ``retain_until`` (``ix_dsr_retain_until``), oldest first."""
    return list(
        db.execute(
            select(_D.id)
            .where(_D.retain_until.is_not(None), _D.retain_until < now)
            .order_by(_D.retain_until, _D.id)
            .limit(limit)
        ).scalars()
    )


def delete_batch(db: Session, ids: list[int]) -> int:
    """Delete requests by id (the retention sweep's step); returns the number deleted."""
    if not ids:
        return 0
    result = db.execute(
        delete(_D).where(_D.id.in_(ids)).execution_options(synchronize_session=False)
    )
    return int(getattr(result, "rowcount", 0) or 0)
