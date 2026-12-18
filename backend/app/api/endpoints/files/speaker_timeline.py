"""Speaker timeline for the file view's minimap: merged turns per speaker, no text."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Header
from fastapi import Response
from sqlalchemy.orm import Session

from app.api.service_scopes import MediaReadContext
from app.api.service_scopes import MediaReadUser
from app.db.base import get_db
from app.schemas.speaker_timeline import SpeakerTimeline
from app.services.speakers.speaker_timeline import speaker_timeline
from app.services.speakers.speaker_timeline import timeline_etag

from .crud import get_media_file_by_uuid

router = APIRouter()


@router.get(
    "/{file_uuid}/speaker-timeline",
    response_model=SpeakerTimeline,
    responses={304: {"description": "The timeline matches the supplied If-None-Match"}},
)
def get_speaker_timeline(
    file_uuid: UUID,
    response: Response,
    current_user: MediaReadUser,
    ctx: MediaReadContext,
    if_none_match: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> SpeakerTimeline | Response:
    """Who spoke when: one speaker's segments merged across gaps under 0.5 s.

    Same access check as ``/segments`` (a file the caller cannot read is a 404). The answer
    carries no names or text, so it is not redacted; names come from the speakers list.
    """
    db_file = get_media_file_by_uuid(
        db, str(file_uuid), current_user.id, bypass=ctx.bypass, organization_id=ctx.org_id
    )
    timeline = speaker_timeline(db, db_file)
    etag = timeline_etag(timeline)
    if if_none_match == etag:
        return Response(status_code=304, headers={"ETag": etag})
    response.headers["ETag"] = etag
    return timeline
