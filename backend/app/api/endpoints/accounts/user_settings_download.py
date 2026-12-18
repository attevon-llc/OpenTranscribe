"""Download settings endpoints under ``/user-settings/download``."""

from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import status
from sqlalchemy.orm import Session

from app import models
from app.api.endpoints.auth import get_current_active_user
from app.core.constants.media_sources import AUDIO_QUALITY_OPTIONS
from app.core.constants.media_sources import DEFAULT_AUDIO_ONLY
from app.core.constants.media_sources import DEFAULT_AUDIO_QUALITY
from app.core.constants.media_sources import DEFAULT_VIDEO_QUALITY
from app.core.constants.media_sources import VALID_AUDIO_QUALITIES
from app.core.constants.media_sources import VALID_VIDEO_QUALITIES
from app.core.constants.media_sources import VIDEO_QUALITY_OPTIONS
from app.db.base import get_db
from app.schemas.download_settings import DownloadSettings
from app.schemas.download_settings import DownloadSettingsUpdate
from app.schemas.download_settings import DownloadSystemDefaults
from app.services.accounts.user_setting_queries import delete_user_settings
from app.services.accounts.user_setting_queries import list_user_settings
from app.services.accounts.user_setting_queries import upsert_user_settings

router = APIRouter()

_DOWNLOAD_DB_KEYS = ["download_video_quality", "download_audio_only", "download_audio_quality"]


# Default values for download settings
DEFAULT_DOWNLOAD_SETTINGS = {
    "video_quality": DEFAULT_VIDEO_QUALITY,
    "audio_only": DEFAULT_AUDIO_ONLY,
    "audio_quality": DEFAULT_AUDIO_QUALITY,
}


def _validate_video_quality(quality: str | None) -> None:
    """Validate video_quality value."""
    if quality is not None and quality not in VALID_VIDEO_QUALITIES:
        raise HTTPException(
            status_code=400,
            detail=f"video_quality must be one of: {VALID_VIDEO_QUALITIES}",
        )


def _validate_audio_quality(quality: str | None) -> None:
    """Validate audio_quality value."""
    if quality is not None and quality not in VALID_AUDIO_QUALITIES:
        raise HTTPException(
            status_code=400,
            detail=f"audio_quality must be one of: {VALID_AUDIO_QUALITIES}",
        )


@router.get("/download", response_model=DownloadSettings)
def get_download_settings(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_user),
) -> DownloadSettings:
    """Get user's download quality settings."""
    download_settings = list_user_settings(db, current_user.id, _DOWNLOAD_DB_KEYS)

    settings_map: dict[str, str] = {
        str(setting.setting_key): str(setting.setting_value) for setting in download_settings
    }

    return DownloadSettings(
        video_quality=settings_map.get("download_video_quality", DEFAULT_VIDEO_QUALITY),
        audio_only=settings_map.get("download_audio_only", "false").lower() == "true",
        audio_quality=settings_map.get("download_audio_quality", DEFAULT_AUDIO_QUALITY),
    )


@router.put("/download", response_model=DownloadSettings)
def update_download_settings(
    *,
    db: Session = Depends(get_db),
    settings_data: DownloadSettingsUpdate,
    current_user: models.User = Depends(get_current_active_user),
) -> DownloadSettings:
    """Update user's download quality settings."""
    update_data = settings_data.model_dump(exclude_none=True)

    if not update_data:
        return get_download_settings(db=db, current_user=current_user)

    _validate_video_quality(update_data.get("video_quality"))
    _validate_audio_quality(update_data.get("audio_quality"))

    setting_mappings = {
        "video_quality": "download_video_quality",
        "audio_only": "download_audio_only",
        "audio_quality": "download_audio_quality",
    }

    unknown = [key for key in update_data if key not in setting_mappings]
    if unknown:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unknown download setting field: '{unknown[0]}'",
        )
    upsert_user_settings(
        db, current_user.id, {setting_mappings[key]: value for key, value in update_data.items()}
    )

    db.commit()

    return get_download_settings(db=db, current_user=current_user)


@router.delete("/download")
def reset_download_settings(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_user),
) -> Any:
    """Reset user's download settings to defaults."""
    deleted_count = delete_user_settings(db, current_user.id, _DOWNLOAD_DB_KEYS)

    db.commit()

    return {
        "message": f"Download settings reset to defaults. Removed {deleted_count} custom settings.",
        "default_settings": DEFAULT_DOWNLOAD_SETTINGS,
    }


@router.get("/download/system-defaults", response_model=DownloadSystemDefaults)
def get_download_system_defaults(
    current_user: models.User = Depends(get_current_active_user),
) -> DownloadSystemDefaults:
    """Get system-level download defaults and available options."""
    return DownloadSystemDefaults(
        video_quality=DEFAULT_VIDEO_QUALITY,
        audio_only=DEFAULT_AUDIO_ONLY,
        audio_quality=DEFAULT_AUDIO_QUALITY,
        available_video_qualities=VIDEO_QUALITY_OPTIONS,
        available_audio_qualities=AUDIO_QUALITY_OPTIONS,
    )
