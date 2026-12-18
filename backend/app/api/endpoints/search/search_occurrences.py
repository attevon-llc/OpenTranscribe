"""``GET /search/occurrences``: every match of a query in one file, paged by cursor (#1076 SQ-P).

The "Show all matches in this file" list. A thin adapter over
``services/search/infile_paging.list_file_occurrences``: the file goes through the permission
chokepoint before OpenSearch is touched (as ``/search/count`` does), the query through the one
syntax parser, and the page is answered with an opaque cursor, never an offset.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import Response
from sqlalchemy.orm import Session

from app.api.deps_context import get_current_context
from app.api.endpoints.auth import get_current_active_user
from app.api.endpoints.search.search_helpers import apply_syntax_or_400
from app.api.rate_limit import get_search_rate_limit
from app.api.rate_limit import limiter
from app.api.rate_limit import user_or_ip_key
from app.db.base import get_db
from app.models.user import User
from app.schemas.search import FileMatchPage
from app.services.access.request_context import RequestContext
from app.services.search.infile_paging import DEFAULT_PAGE_SIZE
from app.services.search.infile_paging import MAX_PAGE_SIZE
from app.services.search.infile_paging import CursorExpiredError
from app.services.search.infile_paging import list_file_occurrences
from app.services.search.search_cursor import CURSOR_MAX_CHARS
from app.services.search.search_cursor import InvalidCursorError

router = APIRouter()


@router.get("/occurrences", response_model=FileMatchPage)
@limiter.limit(get_search_rate_limit(), key_func=user_or_ip_key)
def list_file_matches(
    *,
    request: Request,
    response: Response,
    q: str = Query(..., min_length=1, description="Search query"),
    file_uuid: str = Query(..., description="The file whose matches are listed (its UUID)."),
    cursor: str | None = Query(
        None,
        max_length=CURSOR_MAX_CHARS,
        description="The previous page's `next_cursor`; omit it for the first page.",
    ),
    limit: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE, description="Matches per page"),
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
    _active: User = Depends(get_current_active_user),  # preserve the is_active gate
) -> dict[str, Any]:
    """Every chunk of one file that matches ``q``, in time order, one page at a time.

    Rate-limited like ``/search``: every page masks its snippets under the caller's redaction
    policy. The total is the same on every page.

    Raises:
        HTTPException: 404 when the caller cannot see the file (never 403); 400
            ``invalid_cursor`` for a cursor this server did not issue for this query and file
            (or an invalid query operator); 410 ``cursor_expired`` when the list sat idle past its point in time;
            503 when search is unavailable.
    """
    from app.services.access.uuid_helpers import get_file_by_uuid_with_permission

    # A file the caller cannot open answers exactly like a missing one, so the matches list
    # is no existence oracle for another user's file (#1213).
    get_file_by_uuid_with_permission(
        db,
        file_uuid,
        ctx.user.id,
        bypass=ctx.bypass,
        organization_id=ctx.org_id,
        conceal_inaccessible=True,
    )
    text, query_filters, _ignored = apply_syntax_or_400(db, ctx, q, {})
    # The OpenSearch round trips and the snippet masking follow: release the request
    # transaction first (concurrency audit F4).
    db.close()
    try:
        page = list_file_occurrences(
            text,
            user_id=ctx.user.id,
            file_uuid=file_uuid,
            organization_id=ctx.org_id,
            cursor=cursor,
            limit=limit,
            db=db,
            **query_filters,
        )
    except InvalidCursorError:
        raise HTTPException(status_code=400, detail={"code": "invalid_cursor"}) from None
    except CursorExpiredError:
        raise HTTPException(status_code=410, detail={"code": "cursor_expired"}) from None
    return {
        "occurrences": [
            {
                "snippet": occ.snippet,
                "speaker": occ.speaker,
                "start_time": occ.start_time,
                "end_time": occ.end_time,
                "chunk_index": occ.chunk_index,
            }
            for occ in page.occurrences
        ],
        "total": page.total,
        "next_cursor": page.next_cursor,
    }
