"""The statements of the processing gate (``app.legal.processing_gate``).

Has the owner, or the owner's organization, accepted a document's current text; whose file is
this; load the file to mark it refused. None of these commit. Plan-tested in
``tests/unit/legal/test_legal_query_plans.py``. The acceptance reads take every required
document at once (``tests/unit/legal/test_processing_gate_statement_count.py``).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.legal import registry
from app.legal.acceptance_queries import current_texts
from app.models.legal_acceptance import LegalAcceptance

if TYPE_CHECKING:
    from app.models.media import MediaFile


def user_accepted_keys(
    db: Session, user_id: int, docs: Sequence[registry.LegalDocument]
) -> set[str]:
    """The keys of *docs* whose current text the user personally accepted, in one read."""
    if not docs:
        return set()
    query = select(LegalAcceptance.document_key).where(
        LegalAcceptance.user_id == user_id, current_texts(docs)
    )
    # Organization-scope acceptances (an org admin accepting FOR the org) live in the same
    # table once its ``scope`` column exists; one of those is not the admin's personal one.
    scope_col = getattr(LegalAcceptance, "scope", None)
    if scope_col is not None:
        query = query.where(scope_col == "user")
    return set(db.scalars(query.distinct()))


def org_accepted_keys(
    db: Session, organization_id: int, docs: Sequence[registry.LegalDocument]
) -> set[str]:
    """The keys of *docs* whose current text the organization accepted, in one read."""
    scope_col = getattr(LegalAcceptance, "scope", None)
    org_col = getattr(LegalAcceptance, "organization_id", None)
    if not docs or scope_col is None or org_col is None:
        # A schema without these columns cannot record an organization acceptance.
        return set()
    query = select(LegalAcceptance.document_key).where(
        scope_col == "organization", org_col == organization_id, current_texts(docs)
    )
    return set(db.scalars(query.distinct()))


def file_owner(
    db: Session, *, file_id: int | None = None, file_uuid: str | None = None
) -> tuple[int, int | None] | None:
    """``(user_id, organization_id)`` of the file named by exactly one key, or ``None``."""
    from app.models.media import MediaFile

    query = db.query(MediaFile.user_id, MediaFile.organization_id)
    if file_id is not None:
        row = query.filter(MediaFile.id == file_id).first()
    else:
        row = query.filter(MediaFile.uuid == file_uuid).first()
    return None if row is None else (int(row[0]), row[1])


def media_file(db: Session, file_id: int) -> MediaFile | None:
    """The file with primary key *file_id*, from the session's identity map when loaded."""
    from app.models.media import MediaFile

    return db.get(MediaFile, file_id)
