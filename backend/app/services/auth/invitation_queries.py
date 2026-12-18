"""Invitation listing for the admin invitation route. Does not commit."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models.invitation import UserInvitation

INVITATION_LIST_LIMIT = 500


def get_invitation(db: Session, invitation_id: int) -> UserInvitation | None:
    """The invitation with this primary key, or ``None``."""
    return db.query(UserInvitation).filter(UserInvitation.id == invitation_id).first()


def find_invitation_by_token_hash(db: Session, token_hash: str) -> UserInvitation | None:
    """The invitation holding this link-token SHA-256, or ``None``."""
    return db.query(UserInvitation).filter(UserInvitation.token_hash == token_hash).first()


def list_invitations(db: Session, include_inactive: bool) -> list[UserInvitation]:
    """Newest invitations first; pending only unless ``include_inactive``."""
    query = db.query(UserInvitation)
    if not include_inactive:
        query = query.filter(UserInvitation.used_at.is_(None), UserInvitation.revoked_at.is_(None))
    return (
        query.order_by(UserInvitation.created_at.desc(), UserInvitation.id.desc())
        .limit(INVITATION_LIST_LIMIT)
        .all()
    )
