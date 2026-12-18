"""A file's persisted per-stage timing records, for the processing waterfall (#1171)."""

import uuid as uuid_pkg

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from sqlalchemy.orm import Session

from app.api.deps_context import get_current_context
from app.api.endpoints.auth import get_current_active_user
from app.db.base import get_db
from app.models.user import User
from app.schemas.stage_timing import StageRecordOut
from app.schemas.stage_timing import StageTimingsResponse
from app.services.access.request_context import RequestContext
from app.services.access.uuid_helpers import get_file_by_uuid_with_permission
from app.services.transcription.pipeline_timing_queries import stage_record_position
from app.services.transcription.pipeline_timing_queries import stage_waterfall_page

router = APIRouter()

_MAX_LIMIT = 500


@router.get("/{file_uuid}/stage-timings", response_model=StageTimingsResponse)
def get_stage_timings(
    file_uuid: str,
    after: uuid_pkg.UUID | None = Query(
        None, description="uuid of the last record of the previous page"
    ),
    limit: int = Query(200, ge=1, le=_MAX_LIMIT),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> StageTimingsResponse:
    """The file's stage records in start order (queue wait, run time, outcome, device).

    Gated like every file read: a file the caller cannot open is a 404, never a 403 (#1213).
    """
    media_file = get_file_by_uuid_with_permission(
        db, file_uuid, current_user.id, bypass=ctx.bypass, organization_id=ctx.org_id
    )
    cursor = None
    if after is not None:
        cursor = stage_record_position(db, int(media_file.id), after)
        if cursor is None:
            raise HTTPException(status_code=400, detail="Invalid cursor")
    rows = stage_waterfall_page(db, int(media_file.id), after=cursor, limit=limit + 1)
    page = rows[:limit]
    records = [
        StageRecordOut(
            uuid=rec.uuid,
            task_id=rec.task_id,
            stage=rec.stage,
            source=rec.source,
            started_at=rec.started_at,
            duration_ms=rec.duration_ms,
            outcome=rec.outcome,
            device=rec.device,
            audio_seconds=rec.audio_seconds,
            rtf=rtf,
        )
        for rec, rtf in page
    ]
    return StageTimingsResponse(
        file_id=str(media_file.uuid),
        records=records,
        next_after=page[-1][0].uuid if len(rows) > limit else None,
    )
