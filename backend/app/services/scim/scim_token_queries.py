"""``scim_token`` row lookups. None of these commit."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.db.keyset import Keyset
from app.db.keyset import split_page
from app.models.scim_token import SCIMToken


def find_token_by_hash(db: Session, token_hash: str) -> SCIMToken | None:
    """The token row holding this SHA-256 digest, or ``None``."""
    return db.query(SCIMToken).filter(SCIMToken.token_hash == token_hash).first()


def find_token_by_uuid(db: Session, token_uuid: str) -> SCIMToken | None:
    """The token row with this public UUID, or ``None``."""
    return db.query(SCIMToken).filter(SCIMToken.uuid == token_uuid).first()


#: Newest token first; ``id`` is the primary key, so the order is total and the page is a
#: backward range scan of the primary key index.
TOKEN_KEYSET = Keyset([SCIMToken.id], ["desc"])


def token_page(
    db: Session, *, limit: int, cursor: str | None
) -> tuple[list[SCIMToken], str | None]:
    """One keyset page of tokens, newest first, and the cursor after it.

    Raises:
        InvalidCursorError: ``cursor`` is not a token-list cursor.
    """
    query = db.query(SCIMToken)
    parsed = TOKEN_KEYSET.parse(cursor)
    if parsed is not None:
        query = query.filter(TOKEN_KEYSET.predicate(parsed))
    rows = query.order_by(*TOKEN_KEYSET.order_by()).limit(limit + 1).all()
    return split_page(rows, limit, TOKEN_KEYSET)
