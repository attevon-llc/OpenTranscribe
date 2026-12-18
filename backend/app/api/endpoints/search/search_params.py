"""The filter parameters ``GET /search`` and ``GET /search/facets`` share: one parser for both.

The two routes used to declare the same fourteen query parameters twice, with their own
descriptions and their own copy of the date and collection checks, and a test compared the two
signatures to catch drift. Now both take :func:`search_filter_params` (a FastAPI dependency,
https://fastapi.tiangolo.com/tutorial/dependencies/), so a filter added for one is a filter of
the other by construction, with one description and one validation.

The dependency parses and validates only; it touches no database. The collection is resolved
by visibility in :func:`resolve_filter_kwargs`, which each handler calls inside its own request
transaction (and after the rate limiter on ``/search``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from fastapi import Query
from sqlalchemy.orm import Session

from app.api.endpoints.search.search_helpers import _require_iso_date_bounds
from app.services.access.request_context import RequestContext
from app.services.media_collections.collection_visibility import resolve_collection_filter
from app.utils.language import normalize_language


@dataclass(frozen=True)
class SearchFilterParams:
    """The parsed, validated filter parameters of one search request."""

    speakers: list[str] | None
    tags: list[str] | None
    date_from: str | None
    date_to: str | None
    file_type: list[str] | None
    collection_id: int | None
    collection_uuid: UUID | None
    min_duration: float | None
    max_duration: float | None
    min_file_size: int | None
    max_file_size: int | None
    language: str | None
    title_filter: str | None
    file_uuid: str | None


def search_filter_params(
    speakers: list[str] | None = Query(None, description="Filter by speaker names"),
    tags: list[str] | None = Query(None, description="Filter by tags"),
    date_from: str | None = Query(None, description="Filter from date (ISO format)"),
    date_to: str | None = Query(None, description="Filter to date (ISO format)"),
    file_type: list[str] | None = Query(None, description="Filter by file type: audio, video"),
    collection_id: int | None = Query(
        None,
        description=(
            "Filter by collection integer ID (API callers). A collection the caller "
            "cannot see matches nothing. Mutually exclusive with `collection_uuid`."
        ),
    ),
    collection_uuid: UUID | None = Query(
        None,
        description=(
            "Filter by collection UUID (what the SPA sends). A collection the caller "
            "cannot see matches nothing. Mutually exclusive with `collection_id`."
        ),
    ),
    min_duration: float | None = Query(None, description="Minimum duration in seconds"),
    max_duration: float | None = Query(None, description="Maximum duration in seconds"),
    min_file_size: int | None = Query(None, description="Minimum file size in bytes"),
    max_file_size: int | None = Query(None, description="Maximum file size in bytes"),
    language: str | None = Query(None, description="Filter by language code"),
    title_filter: str | None = Query(
        None, description="Filter by filename/title (substring match)"
    ),
    file_uuid: str | None = Query(
        None,
        description=(
            "Scope results to a single file (its UUID). Used by the in-page transcript "
            "find bar to list every match across the whole paginated transcript."
        ),
    ),
) -> SearchFilterParams:
    """Parse and validate the shared filters: 400 on a bad date or on both collection forms."""
    _require_iso_date_bounds(date_from=date_from, date_to=date_to)
    if language:
        language = normalize_language(language)
        if language is None:
            raise HTTPException(status_code=400, detail="Unknown language code")
    if collection_uuid is not None and collection_id is not None:
        raise HTTPException(
            status_code=400, detail="Pass collection_uuid or collection_id, not both"
        )
    return SearchFilterParams(
        speakers=speakers,
        tags=tags,
        date_from=date_from,
        date_to=date_to,
        file_type=file_type,
        collection_id=collection_id,
        collection_uuid=collection_uuid,
        min_duration=min_duration,
        max_duration=max_duration,
        min_file_size=min_file_size,
        max_file_size=max_file_size,
        language=language,
        title_filter=title_filter,
        file_uuid=file_uuid,
    )


def resolve_filter_kwargs(
    db: Session, ctx: RequestContext, params: SearchFilterParams
) -> dict[str, Any]:
    """The search services' filter keywords, the collection resolved by visibility.

    Every leg filters by the RESOLVED id: a collection the caller cannot see narrows to
    nothing instead of answering differently for it.
    """
    return {
        "speakers": params.speakers,
        "tags": params.tags,
        "date_from": params.date_from,
        "date_to": params.date_to,
        "file_type": params.file_type,
        "collection_id": resolve_collection_filter(
            db,
            user_id=ctx.user.id,
            organization_id=ctx.org_id,
            collection_uuid=params.collection_uuid,
            collection_id=params.collection_id,
        ),
        "min_duration": params.min_duration,
        "max_duration": params.max_duration,
        "min_file_size": params.min_file_size,
        "max_file_size": params.max_file_size,
        "language": params.language,
        "title_filter": params.title_filter,
        "file_uuid": params.file_uuid,
    }
