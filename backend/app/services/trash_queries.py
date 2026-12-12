"""The trash list's keyset page (``GET /files/trash``); who may see which rows is ``trash_access``.

Newest deletion first, ``id`` as the tie-break. ``deleted_at`` is declared NOT NULL to the keyset
although the column is nullable: every row of ``trash_access.trash_query`` has it set, so the
two-key row comparison ``(deleted_at, id) < (x, y)`` is exact and an index condition on
``ix_media_file_trash_user`` / ``ix_media_file_trash_org`` (``app/db/list_indexes.py``).
"""

from __future__ import annotations

from sqlalchemy.orm import Query

from app.db.keyset import Keyset
from app.db.keyset import split_page
from app.models.media import MediaFile

TRASH_KEYSET = Keyset([MediaFile.deleted_at, MediaFile.id], ["desc", "desc"])


def trash_page(
    query: Query[MediaFile], *, cursor: str | None, limit: int
) -> tuple[list[MediaFile], str | None]:
    """One page of a trash query (``trash_access.trash_query``) and the cursor after it.

    Raises:
        InvalidCursorError: ``cursor`` is not a trash cursor (the API answers 422).
    """
    values = TRASH_KEYSET.parse(cursor)
    if values is not None:
        query = query.filter(TRASH_KEYSET.predicate(values))
    rows = query.order_by(*TRASH_KEYSET.order_by()).limit(limit + 1).all()
    return split_page(rows, limit, TRASH_KEYSET)
