"""The ``cursor`` query parameter shared by the audit-log list endpoints."""

from __future__ import annotations

from fastapi import HTTPException
from fastapi import Query

from app.auth.audit_cursor import MAX_CURSOR_CHARS
from app.auth.audit_cursor import InvalidAuditCursorError
from app.auth.audit_cursor import decode_cursor


def audit_cursor_param(
    cursor: str | None = Query(
        None,
        max_length=MAX_CURSOR_CHARS,
        description="Opaque token from the previous page's `next_cursor`; omit for the first page",
    ),
) -> str | None:
    """Return the cursor if it is one this API issued, else answer 422."""
    if cursor:
        try:
            decode_cursor(cursor)
        except InvalidAuditCursorError as e:
            raise HTTPException(status_code=422, detail="Invalid cursor") from e
    return cursor
