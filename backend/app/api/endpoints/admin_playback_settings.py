"""Admin card for the playback settings: ``GET`` and ``PUT /admin/settings/playback``."""

from fastapi import APIRouter
from fastapi import Depends
from sqlalchemy.orm import Session

from app.api.endpoints.auth import get_current_admin_user
from app.db.base import get_db
from app.models.user import User
from app.schemas.playback import PlaybackSettingsResponse
from app.schemas.playback import PlaybackSettingsUpdate
from app.services.playback import settings as playback_settings

router = APIRouter()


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
    )


@router.put("/settings/playback", response_model=PlaybackSettingsResponse)
def update_playback_settings(
    update: PlaybackSettingsUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_admin_user),
) -> PlaybackSettingsResponse:
    """Change how undecodable media plays; an omitted field keeps its value (admin only)."""
    saved = playback_settings.update_settings(
        db,
        video_transcode=update.video_transcode,
        max_height=update.max_height,
        video_encoder=update.video_encoder,
    )
    return PlaybackSettingsResponse(
        video_transcode=saved.video_transcode,
        max_height=saved.max_height,
        video_encoder=saved.video_encoder,
    )
