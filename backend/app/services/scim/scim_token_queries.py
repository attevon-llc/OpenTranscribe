"""``scim_token`` row lookups. None of these commit."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models.scim_token import SCIMToken


def find_token_by_hash(db: Session, token_hash: str) -> SCIMToken | None:
    """The token row holding this SHA-256 digest, or ``None``."""
    return db.query(SCIMToken).filter(SCIMToken.token_hash == token_hash).first()


def find_token_by_uuid(db: Session, token_uuid: str) -> SCIMToken | None:
    """The token row with this public UUID, or ``None``."""
    return db.query(SCIMToken).filter(SCIMToken.uuid == token_uuid).first()
