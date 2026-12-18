"""SQL behind ``redact_view``: file scopes, the scopes that hold a machine identity, gender votes.

The repository layer of the response-shaping view: helpers take the session first, never commit.
The callers decide in Python (the policy has layers and hooks SQL cannot ask) and only then ask for
the rows the decision selects. Plans are pinned by ``tests/unit/privacy/test_privacy_sql_plans.py``.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import TYPE_CHECKING
from typing import Any

from sqlalchemy import ColumnElement
from sqlalchemy import Row
from sqlalchemy import Select
from sqlalchemy import and_
from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy import select

from app.models.media import MediaFile
from app.models.speaker import Speaker

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def file_scope_rows(db: Session, file_ids: Collection[int]) -> list[Row[Any]]:
    """``(id, user_id, organization_id)`` of the files asked about (primary keys)."""
    return (
        db.query(MediaFile.id, MediaFile.user_id, MediaFile.organization_id)
        .filter(MediaFile.id.in_(file_ids))
        .all()
    )


def scopes_carrying(
    db: Session, file_ids_select: Any, carries: ColumnElement[bool]
) -> list[tuple[int, int | None]]:
    """The DISTINCT ``(owner, organization)`` of the files that hold a speaker satisfying ``carries``.

    Only files in ``file_ids_select`` count.
    """
    rows = db.execute(
        select(MediaFile.user_id, MediaFile.organization_id)
        .where(
            MediaFile.id.in_(file_ids_select),
            MediaFile.id.in_(select(Speaker.media_file_id).where(carries)),
        )
        .distinct()
    ).all()
    return [(int(u), int(o) if o is not None else None) for u, o in rows]


def files_of_off_scopes(file_ids_select: Any, owners_by_org: dict[int | None, set[int]]) -> Select:
    """``media_file.id`` of the files in ``file_ids_select`` owned inside one of the scopes.

    One ``OR`` arm per organization (``IS NULL`` for personal scope, ``= org`` otherwise) with its
    owners as an ``IN`` list: never ``tuple_(...).in_(...)``, where ``(user, NULL) IN (...)`` is
    NULL in SQL and would let every personal-workspace row through. A building block for the
    caller's own statement; it runs nothing.
    """
    in_off_scope = or_(
        *(
            and_(
                MediaFile.organization_id.is_(None)
                if org_id is None
                else MediaFile.organization_id == org_id,
                MediaFile.user_id.in_(sorted(owners)),
            )
            for org_id, owners in sorted(
                owners_by_org.items(), key=lambda item: (item[0] is not None, item[0] or 0)
            )
        )
    )
    return select(MediaFile.id).where(MediaFile.id.in_(file_ids_select), in_off_scope)


def majority_gender_rows(
    db: Session, all_inferred_ids: Collection[int], confirmed_only_ids: Collection[int]
) -> list[Row[Any]]:
    """``(profile_id, predicted_gender)`` of each profile's most common gender, in one statement.

    A profile in ``all_inferred_ids`` is voted on by every speaker with a predicted gender; one in
    ``confirmed_only_ids`` by the speakers whose gender a person confirmed.
    """
    votes = (
        db.query(
            Speaker.profile_id,
            Speaker.predicted_gender,
            func.count().label("cnt"),
            func.row_number()
            .over(partition_by=Speaker.profile_id, order_by=func.count().desc())
            .label("rn"),
        )
        .filter(
            Speaker.predicted_gender.isnot(None),
            or_(
                Speaker.profile_id.in_(all_inferred_ids),
                and_(
                    Speaker.profile_id.in_(confirmed_only_ids),
                    Speaker.gender_confirmed_by_user.is_(True),
                ),
            ),
        )
        .group_by(Speaker.profile_id, Speaker.predicted_gender)
        .subquery()
    )
    winners: list[Row[Any]] = (
        db.query(votes.c.profile_id, votes.c.predicted_gender).filter(votes.c.rn == 1).all()
    )
    return winners
