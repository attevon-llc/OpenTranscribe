"""Statements of the organization content transfer (``org_content_transfer``).

Repository layer: every function takes the session first and never commits. The table lists
(which models move, by which owner column) stay with the service, which passes them in as
``(result key, model, column)`` triples.

Id lists travel as ONE array parameter (``col = ANY(:ids)``,
https://www.postgresql.org/docs/17/functions-comparisons.html#FUNCTIONS-COMPARISONS-ANY-SOME),
so a transfer of any size is one statement per table, not one per 5000-id chunk.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import ARRAY
from sqlalchemy import Text
from sqlalchemy import any_
from sqlalchemy import bindparam
from sqlalchemy import cast
from sqlalchemy import exists
from sqlalchemy import func
from sqlalchemy import literal
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import union_all
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.organization import OrganizationMembership
from app.models.speaker import SpeakerCluster
from app.models.speaker import SpeakerProfile
from app.models.user import User
from app.services.holds.hold_guard import held_pred
from app.services.holds.hold_guard import not_held_pred

Table = tuple[str, Any, str]


def _any_of(column: Any, values: Sequence[Any]) -> Any:
    """``column = ANY(:values)`` with the list bound as a single typed array parameter."""
    return column == any_(bindparam("ids", list(values), type_=ARRAY(column.type), unique=True))


def active_admin_ids(db: Session, organization_id: int, *, excluding: int) -> list[int]:
    """Active ``org:admin`` user ids, longest-standing membership first."""
    rows = db.execute(
        select(OrganizationMembership.user_id)
        .join(User, User.id == OrganizationMembership.user_id)
        .where(
            OrganizationMembership.organization_id == organization_id,
            OrganizationMembership.role == "org:admin",
            OrganizationMembership.user_id != excluding,
            User.is_active.is_(True),
        )
        .order_by(OrganizationMembership.created_at, OrganizationMembership.id)
    )
    return [int(row[0]) for row in rows]


def has_org_content(
    db: Session, organization_id: int, user_id: int, tables: Sequence[Table]
) -> bool:
    """Whether the user owns a file or a row of ``tables`` stamped with the organization."""
    owns = [
        exists().where(MediaFile.organization_id == organization_id, MediaFile.user_id == user_id)
    ]
    owns.extend(
        exists().where(model.organization_id == organization_id, getattr(model, column) == user_id)
        for _key, model, column in tables
    )
    return bool(db.scalar(select(or_(*owns))))


def movable_file_ids(db: Session, organization_id: int, user_id: int) -> list[int]:
    """The user's files of the organization that are not under a legal hold."""
    rows = db.execute(
        select(MediaFile.id)
        .where(
            MediaFile.organization_id == organization_id,
            MediaFile.user_id == user_id,
            not_held_pred(),
        )
        .order_by(MediaFile.id)
    )
    return [int(r[0]) for r in rows]


def count_held_files(db: Session, organization_id: int, user_id: int) -> int:
    """How many of the user's files of the organization are under a legal hold."""
    return int(
        db.scalar(
            select(func.count(MediaFile.id)).where(
                MediaFile.organization_id == organization_id,
                MediaFile.user_id == user_id,
                held_pred(),
            )
        )
        or 0
    )


def _ids_by_key(db: Session, selects: list[Any], tables: Sequence[Table]) -> dict[str, list[Any]]:
    """Run the per-table id selects as one ``UNION ALL`` and give each key its ids, typed."""
    kinds = {key: model.id.type.python_type for key, model, _column in tables}
    out: dict[str, list[Any]] = {key: [] for key in kinds}
    if not selects:
        return out
    for key, raw in db.execute(union_all(*selects)):
        out[key].append(kinds[key](raw))
    return out


def file_row_ids(
    db: Session, tables: Sequence[Table], file_ids: Sequence[int], from_user_id: int
) -> dict[str, list[Any]]:
    """Per table, the ids of the departing member's rows that hang off the moved files."""
    if not file_ids:
        return {key: [] for key, _model, _column in tables}
    selects = [
        select(literal(key).label("key"), cast(model.id, Text).label("row_id")).where(
            _any_of(getattr(model, column), file_ids), model.user_id == from_user_id
        )
        for key, model, column in tables
    ]
    return _ids_by_key(db, selects, tables)


def org_row_ids(
    db: Session, tables: Sequence[Table], organization_id: int, from_user_id: int
) -> dict[str, list[Any]]:
    """Per table, the ids of the organization's rows the departing member owns."""
    selects = [
        select(literal(key).label("key"), cast(model.id, Text).label("row_id")).where(
            model.organization_id == organization_id, getattr(model, column) == from_user_id
        )
        for key, model, column in tables
    ]
    return _ids_by_key(db, selects, tables)


def reown_rows(db: Session, model: Any, column: str, ids: Sequence[Any], to_user_id: int) -> None:
    """Re-own ``ids`` in one UPDATE; the caller owns the savepoint and the commit.

    ``owner_since`` is the wall clock, not the transaction's ``now()``: it must read after an
    erasure that completed while this transaction was open (``models/ownership``).
    """
    db.execute(
        update(model)
        .where(_any_of(model.id, ids))
        .values({column: to_user_id, "owner_since": func.clock_timestamp()})
        .execution_options(synchronize_session=False)
    )


def profile_ids_of(db: Session, profile_ids: Sequence[int], owner_id: int) -> list[int]:
    """Of ``profile_ids``, those now owned by ``owner_id``."""
    rows = db.execute(
        select(SpeakerProfile.id).where(
            _any_of(SpeakerProfile.id, profile_ids), SpeakerProfile.user_id == owner_id
        )
    )
    return [int(r[0]) for r in rows]


def cluster_uuids_of(db: Session, cluster_ids: Sequence[int], owner_id: int) -> list[str]:
    """Of ``cluster_ids``, the public uuids of those now owned by ``owner_id``."""
    rows = db.execute(
        select(SpeakerCluster.uuid).where(
            _any_of(SpeakerCluster.id, cluster_ids), SpeakerCluster.user_id == owner_id
        )
    )
    return [str(r[0]) for r in rows]
