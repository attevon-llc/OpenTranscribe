"""Admin card for the playback settings and the pre-render backfill.

``GET`` and ``PUT /admin/settings/playback`` read and change the settings; ``POST
/admin/playback/pre-render`` stores a render of every existing video that needs one.
"""

import logging

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import status
from kombu.exceptions import KombuError
from sqlalchemy.orm import Session

from app.api.endpoints.auth import get_current_admin_user
from app.db.base import get_db
from app.models.user import User
from app.schemas.playback import PlaybackSettingsResponse
from app.schemas.playback import PlaybackSettingsUpdate
from app.schemas.playback import PreRenderBackfillResponse
from app.services.playback import pre_render_service
from app.services.playback import settings as playback_settings

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/settings/playback", response_model=PlaybackSettingsResponse)
def get_playback_settings(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_admin_user),
) -> PlaybackSettingsResponse:
    """Read how undecodable media plays (admin only)."""
    current = playback_settings.get_settings(db)
    return PlaybackSettingsResponse(
        video_transcode=current.video_transcode,
        max_height=current.max_height,
        video_encoder=current.video_encoder,
        storage_mode=current.storage_mode,
    )


@router.put("/settings/playback", response_model=PlaybackSettingsResponse)
def update_playback_settings(
    update: PlaybackSettingsUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_admin_user),
) -> PlaybackSettingsResponse:
    """Change how undecodable media plays; an omitted field keeps its value (admin only).

    Under ``pre_render``, a change that makes stored renders stale (height, transcode) queues
    their re-render.
    """
    before = playback_settings.get_settings(db)
    saved = playback_settings.update_settings(
        db,
        video_transcode=update.video_transcode,
        max_height=update.max_height,
        video_encoder=update.video_encoder,
        storage_mode=update.storage_mode,
    )
    pre_render_service.rerender_after_change(before, saved)
    return PlaybackSettingsResponse(
        video_transcode=saved.video_transcode,
        max_height=saved.max_height,
        video_encoder=saved.video_encoder,
        storage_mode=saved.storage_mode,
    )


@router.post(
    "/playback/pre-render",
    response_model=PreRenderBackfillResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={409: {"description": "The storage mode is not pre_render."}},
)
def start_pre_render_backfill(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_admin_user),
) -> PreRenderBackfillResponse:
    """Queue a stored render of every existing video that needs one (admin only).

    The pass runs in the background at maintenance priority and is safe to run again: a file whose
    stored render was made for the current settings is skipped; one made for another height or
    route is rendered again.
    """
    if playback_settings.get_settings(db).storage_mode != "pre_render":
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Set the playback storage mode to pre-render first"
        )
    try:
        pre_render_service.queue_backfill()
    except (KombuError, OSError):
        logger.error("Could not queue the pre-render backfill", exc_info=True)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "The task queue is not reachable"
        ) from None
    return PreRenderBackfillResponse(status="queued")
