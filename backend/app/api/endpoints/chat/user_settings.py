"""Per-user chat preferences (``/user-settings/chat``).

Follows the redaction-settings pattern: preferences live in ``UserSetting`` rows
with coded defaults, no ``.env`` vars, and unset fields fall back to the constant
rather than being written eagerly.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter
from fastapi import Depends
from sqlalchemy.orm import Session

from app import models
from app.api.endpoints.auth import get_current_active_user
from app.api.endpoints.chat.common import USER_SETTING_KEYS
from app.api.endpoints.chat.common import read_user_chat_settings
from app.db.base import get_db
from app.schemas.chat import ChatUserSettings
from app.schemas.chat import ChatUserSettingsUpdate
from app.services.chat.conversation_queries import delete_settings
from app.services.chat.settings import ChatSettings
from app.services.chat.settings import apply_user_preferences
from app.services.chat.settings import get_chat_settings

logger = logging.getLogger(__name__)

router = APIRouter()


def build_user_settings(prefs: dict, admin: ChatSettings) -> ChatUserSettings:
    """Attach the effective values the user's chats get to their stored preferences."""
    effective = apply_user_preferences(admin, rerank_enabled=prefs["rerank_enabled"])
    return ChatUserSettings(**prefs, effective_rerank_enabled=effective.rerank_enabled)


def _load(db: Session, user_id: int) -> ChatUserSettings:
    return build_user_settings(read_user_chat_settings(db, user_id), get_chat_settings(db))


@router.get("/chat", response_model=ChatUserSettings)
def get_chat_user_settings(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_user),
) -> ChatUserSettings:
    """Return the caller's chat preferences (coded defaults for unset fields)."""
    return _load(db, current_user.id)


@router.put("/chat", response_model=ChatUserSettings)
def update_chat_user_settings(
    body: ChatUserSettingsUpdate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_user),
) -> ChatUserSettings:
    """Update the caller's chat preferences (only provided fields)."""
    from app.services.accounts.user_setting_queries import upsert_user_settings

    upsert_user_settings(
        db,
        current_user.id,
        {
            USER_SETTING_KEYS[field]: value
            for field, value in body.model_dump(exclude_none=True).items()
        },
    )
    db.commit()

    return _load(db, current_user.id)


@router.delete("/chat")
def reset_chat_user_settings(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_user),
) -> dict:
    """Reset the caller's chat preferences to defaults."""
    delete_settings(db, current_user.id, USER_SETTING_KEYS.values())
    db.commit()
    return {"message": "Chat settings reset to defaults"}
