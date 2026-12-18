"""Every statement over ``legal_acceptance`` that reads or pages it (the DB side of ``app.legal``).

Writes go through :func:`app.legal.acceptance.record_acceptance`, which owns its commit. The
reads here never commit; each is plan-tested (``tests/unit/privacy/test_legal_acceptance_query_plans.py``
for the page, ``tests/unit/legal/test_legal_query_plans.py`` for the lookups).
"""

from __future__ import annotations

import uuid as uuid_pkg
from collections.abc import Sequence

from sqlalchemy import ColumnElement
from sqlalchemy import select
from sqlalchemy import tuple_
from sqlalchemy.orm import Session

from app.db.keyset import Keyset
from app.db.keyset import after
from app.db.keyset import split_page
from app.legal import registry
from app.models.legal_acceptance import LegalAcceptance
from app.models.organization import Organization
from app.models.user import User


def find_acceptance(
    db: Session, user_id: int, doc: registry.LegalDocument
) -> LegalAcceptance | None:
    """The user's acceptance of *doc*'s CURRENT text, if any."""
    return db.execute(
        select(LegalAcceptance).where(
            LegalAcceptance.user_id == user_id,
            LegalAcceptance.scope == "user",
            LegalAcceptance.document_key == doc.key,
            LegalAcceptance.sha256 == doc.sha256,
        )
    ).scalar_one_or_none()


def find_org_acceptance(
    db: Session, organization_uuid: uuid_pkg.UUID, doc: registry.LegalDocument
) -> LegalAcceptance | None:
    """The organization's own acceptance (``scope='organization'``) of *doc*'s CURRENT text."""
    return db.execute(
        select(LegalAcceptance).where(
            LegalAcceptance.organization_uuid == organization_uuid,
            LegalAcceptance.scope == "organization",
            LegalAcceptance.document_key == doc.key,
            LegalAcceptance.sha256 == doc.sha256,
        )
    ).scalar_one_or_none()


def current_texts(docs: Sequence[registry.LegalDocument]) -> ColumnElement[bool]:
    """``(document_key, sha256)`` is one of *docs*' current texts."""
    return tuple_(LegalAcceptance.document_key, LegalAcceptance.sha256).in_(
        [(doc.key, doc.sha256) for doc in docs]
    )


def user_acceptances(
    db: Session, user_id: int, docs: Sequence[registry.LegalDocument]
) -> dict[str, LegalAcceptance]:
    """The user's own acceptances of *docs*' CURRENT texts, by document key, in one read."""
    if not docs:
        return {}
    rows = db.scalars(
        select(LegalAcceptance).where(
            LegalAcceptance.user_id == user_id,
            LegalAcceptance.scope == "user",
            current_texts(docs),
        )
    )
    return {row.document_key: row for row in rows}


def org_acceptances(
    db: Session, organization_uuid: uuid_pkg.UUID, docs: Sequence[registry.LegalDocument]
) -> dict[str, LegalAcceptance]:
    """The organization's own acceptances of *docs*' CURRENT texts, by key, in one read."""
    if not docs:
        return {}
    rows = db.scalars(
        select(LegalAcceptance).where(
            LegalAcceptance.organization_uuid == organization_uuid,
            LegalAcceptance.scope == "organization",
            current_texts(docs),
        )
    )
    return {row.document_key: row for row in rows}


def organization_uuid(db: Session, org_id: int | None) -> uuid_pkg.UUID | None:
    """The public uuid of organization *org_id*; ``None`` when no organization is given."""
    if org_id is None:
        return None
    return db.execute(select(Organization.uuid).where(Organization.id == org_id)).scalar_one()


#: Newest acceptance first, ``id`` as the tie-break; ``accepted_at`` is NOT NULL, so the cursor is
#: one row comparison. Served backward by ``ix_legal_acceptance_accepted_at_id`` (instance-wide)
#: and ``ix_legal_acceptance_org_accepted_at_id`` (one organization).
ACCEPTANCE_KEYSET = Keyset([LegalAcceptance.accepted_at, LegalAcceptance.id], ["desc", "desc"])


def list_acceptances_with_email(
    db: Session, organization_id: int | None = None, *, cursor: str | None, limit: int
) -> tuple[list[tuple[LegalAcceptance, str | None]], str | None]:
    """A keyset page of stored acceptances, newest first, with the accepting user's email.

    The join is OUTER: a record can outlive the account that made it. *organization_id*
    narrows the list to rows recorded in that organization.

    Returns:
        ``(rows, next_cursor)``; ``next_cursor`` is ``None`` on the last page.

    Raises:
        InvalidCursorError: *cursor* is not an acceptance cursor (the API answers 422).
    """
    query = select(LegalAcceptance, User.email).outerjoin(User, User.id == LegalAcceptance.user_id)
    if organization_id is not None:
        query = query.where(LegalAcceptance.organization_id == organization_id)
    query = after(query, ACCEPTANCE_KEYSET, ACCEPTANCE_KEYSET.parse(cursor))
    rows = db.execute(query.order_by(*ACCEPTANCE_KEYSET.order_by()).limit(limit + 1)).all()
    page, next_cursor = split_page(
        rows, limit, ACCEPTANCE_KEYSET, values=lambda row: (row[0].accepted_at, row[0].id)
    )
    return [(r, email) for r, email in page], next_cursor
