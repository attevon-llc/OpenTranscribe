"""Admin endpoints for inspecting end-to-end pipeline timing.

Exposes the ``benchmark:{task_id}`` Redis hash and the durable
``file_pipeline_timing`` table. See ``docs-site/docs/developer-guide/pipeline-timing.md`` for the
marker reference and interpretation notes.

Guarded by the admin dependency plus the deployment-scope right: the timing rows span every
tenant's files, so in a multi-tenant deployment only a super admin may read them.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Path
from fastapi import Query
from fastapi import status
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from redis.exceptions import RedisError
from sqlalchemy.orm import Session

from app.api.deps_context import get_current_context
from app.api.endpoints.auth import get_current_admin_user
from app.db.base import get_db
from app.db.keyset import PAGE_LIMIT_MAX
from app.models.pipeline_timing import FilePipelineTiming
from app.models.user import User
from app.services.access.request_context import RequestContext
from app.services.accounts.user_queries import get_user_by_uuid
from app.services.transcription.pipeline_timing_queries import get_timing_by_task_id
from app.services.transcription.pipeline_timing_queries import list_timing_page
from app.services.transcription.pipeline_timing_queries import timing_public_ids
from app.services.transcription.pipeline_timing_service import build_row_payload
from app.utils import benchmark_timing

logger = logging.getLogger(__name__)

router = APIRouter()

_AUTH_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"description": "No valid session or token."},
    403: {"description": "The caller is not an administrator, or the scope is not the deployment."},
}

#: Most rows one page may hold; the keyset module's own page ceiling, so every cursor-paged list
#: of the API caps alike.
_PAGE_MAX = PAGE_LIMIT_MAX
#: A cursor is base64 of a version byte and two key values (a timestamp and a task id <= 64).
_CURSOR_MAX = 512


class TimingRow(BaseModel):
    """One persisted timing row: the named fields plus every marker column of the table."""

    model_config = ConfigDict(extra="allow")

    task_id: str
    file_uuid: str | None = Field(description="Public id of the file.")
    user_uuid: str | None = Field(description="Public id of the owner.")
    created_at: str | None = Field(description="ISO 8601 timestamp.")
    audio_duration_s: float | None = None
    file_size_bytes: int | None = None
    whisper_model: str | None = None
    asr_provider: str | None = None
    http_flow: str | None = None
    user_perceived_duration_ms: int | None = None
    fully_indexed_duration_ms: int | None = None


class TimingSummaryRow(BaseModel):
    """The headline durations and context of one timing row."""

    task_id: str
    file_uuid: str | None
    user_uuid: str | None
    created_at: str | None
    audio_duration_s: float | None
    file_size_bytes: int | None
    whisper_model: str | None
    asr_provider: str | None
    http_flow: str | None
    user_perceived_duration_ms: int | None
    fully_indexed_duration_ms: int | None
    cpu_worker_cold: str | None
    gpu_worker_cold: str | None
    concurrent_files_at_dispatch: int | None


class TimingDetail(BaseModel):
    """The merged Redis and Postgres timing view of one task."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "task_id": "6f1c0a52-3c1e-4c9e-9a53-0d6f2f0f7c11",
                "source": ["postgres"],
                "markers_raw": {},
                "derived_from_redis": {},
                "persisted": None,
            }
        }
    )

    task_id: str
    source: list[str] = Field(description="Where the data came from: redis, postgres or both.")
    markers_raw: dict[str, Any] = Field(description="The live benchmark hash (24 h TTL).")
    derived_from_redis: dict[str, Any] = Field(description="Durations derived from the hash.")
    persisted: TimingRow | None = Field(description="The durable row, or null.")


class TimingPage(BaseModel):
    """One page of persisted timing rows, newest first."""

    count: int = Field(description="Rows on this page.")
    items: list[TimingRow]
    next_cursor: str | None = Field(
        default=None, description="Pass as ``cursor`` for the next page; null on the last page."
    )


class TimingSummaryPage(BaseModel):
    """One page of the compact timing projection, newest first."""

    count: int
    items: list[TimingSummaryRow]
    next_cursor: str | None = Field(default=None, description="As for the full list.")


#: The integer foreign keys of a timing row: never on the wire, named by uuid instead (BE-10).
_INTEGER_KEYS = frozenset({"file_id", "user_id"})


def _row_to_dict(
    row: FilePipelineTiming, file_uuids: dict[int, str], user_uuids: dict[int, str]
) -> dict[str, Any]:
    """Serialize a ``FilePipelineTiming`` row, its file and owner named by uuid."""
    data: dict[str, Any] = {}
    for column in row.__table__.columns:
        if column.name in _INTEGER_KEYS:
            continue
        value = getattr(row, column.name)
        if column.name == "created_at" and value is not None:
            data[column.name] = value.isoformat()
        else:
            data[column.name] = value
    data["file_uuid"] = file_uuids.get(row.file_id)
    data["user_uuid"] = user_uuids.get(row.user_id) if row.user_id is not None else None
    return data


@router.get(
    "/timing/{task_id}",
    response_model=TimingDetail,
    summary="Pipeline timing of one task",
    responses={
        **_AUTH_RESPONSES,
        404: {"description": "Neither Redis nor Postgres holds data for the task id."},
        503: {"description": "The timing store (Redis) is unavailable."},
    },
)
def get_timing(
    task_id: str = Path(max_length=64, description="The Celery task id."),
    current_user: User = Depends(get_current_admin_user),
    ctx: RequestContext = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> TimingDetail:
    """Return all timing data for a single task_id.

    Merges the live Redis ``benchmark:{task_id}`` hash (volatile, 24h TTL)
    with the durable ``file_pipeline_timing`` row (persisted at
    postprocess_end). When both are present, derived durations are
    recomputed from the Redis hash.
    """
    ctx.bypass.require_deployment_scope("Reading the pipeline timing")
    try:
        raw = benchmark_timing.fetch_all_strict(task_id)
    except RedisError as exc:
        logger.exception("Timing read for task_id=%s failed: Redis unavailable", task_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Timing store (Redis) is unavailable; this is not the same as no data.",
        ) from exc
    persisted = get_timing_by_task_id(db, task_id)

    if not raw and not persisted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No timing data found for task_id={task_id}",
        )

    sources = (["redis"] if raw else []) + (["postgres"] if persisted else [])
    return TimingDetail(
        task_id=task_id,
        source=sources,
        markers_raw=raw,
        derived_from_redis=build_row_payload(raw) if raw else {},
        persisted=TimingRow(**_row_to_dict(persisted, *timing_public_ids(db, [persisted])))
        if persisted
        else None,
    )


@router.get(
    "/timing",
    response_model=TimingPage,
    summary="Recent pipeline timing rows",
    responses={**_AUTH_RESPONSES, 422: {"description": "Bad limit, user uuid or cursor."}},
)
def list_recent_timings(
    limit: int = Query(50, ge=1, le=_PAGE_MAX),
    cursor: str | None = Query(
        None, max_length=_CURSOR_MAX, description="``next_cursor`` of the previous page."
    ),
    user_uuid: UUID | None = Query(None, description="Filter by the owning user's uuid"),
    current_user: User = Depends(get_current_admin_user),
    ctx: RequestContext = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> TimingPage:
    """Return one keyset page of persisted timing rows, most recent first.

    An unknown ``user_uuid`` matches nothing (an empty page, never every row). ``limit`` is
    capped at the keyset page ceiling (100), the same for every cursor-paged list.
    """
    ctx.bypass.require_deployment_scope("Reading the pipeline timing")
    owner_id: int | None = None
    if user_uuid is not None:
        owner = get_user_by_uuid(db, user_uuid)
        if owner is None:
            return TimingPage(count=0, items=[])
        owner_id = int(owner.id)
    rows, next_cursor = list_timing_page(db, limit, cursor, owner_id)
    file_uuids, user_uuids = timing_public_ids(db, rows)
    return TimingPage(
        count=len(rows),
        items=[TimingRow(**_row_to_dict(r, file_uuids, user_uuids)) for r in rows],
        next_cursor=next_cursor,
    )


@router.get(
    "/timing-summary/recent",
    response_model=TimingSummaryPage,
    summary="Recent pipeline timing, headline durations only",
    responses={**_AUTH_RESPONSES, 422: {"description": "Bad limit or cursor."}},
)
def list_recent_timings_summary(
    limit: int = Query(50, ge=1, le=_PAGE_MAX),
    cursor: str | None = Query(
        None, max_length=_CURSOR_MAX, description="``next_cursor`` of the previous page."
    ),
    current_user: User = Depends(get_current_admin_user),
    ctx: RequestContext = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> TimingSummaryPage:
    """Compact projection: headline durations and context only, one keyset page.

    Useful for dashboards that do not need the 30+ individual markers.
    """
    ctx.bypass.require_deployment_scope("Reading the pipeline timing")
    rows, next_cursor = list_timing_page(db, limit, cursor)
    file_uuids, user_uuids = timing_public_ids(db, rows)
    items = [
        TimingSummaryRow(
            task_id=r.task_id,
            file_uuid=file_uuids.get(r.file_id),
            user_uuid=user_uuids.get(r.user_id) if r.user_id is not None else None,
            created_at=r.created_at.isoformat() if r.created_at else None,
            audio_duration_s=r.audio_duration_s,
            file_size_bytes=r.file_size_bytes,
            whisper_model=r.whisper_model,
            asr_provider=r.asr_provider,
            http_flow=r.http_flow,
            user_perceived_duration_ms=r.user_perceived_duration_ms,
            fully_indexed_duration_ms=r.fully_indexed_duration_ms,
            cpu_worker_cold=r.cpu_worker_cold,
            gpu_worker_cold=r.gpu_worker_cold,
            concurrent_files_at_dispatch=r.concurrent_files_at_dispatch,
        )
        for r in rows
    ]
    return TimingSummaryPage(count=len(items), items=items, next_cursor=next_cursor)
