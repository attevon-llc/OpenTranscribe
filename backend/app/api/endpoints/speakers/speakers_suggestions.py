"""Speaker verify / confirm-gender routes and the accept/reject suggestion helpers."""

import logging
from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import status
from sqlalchemy.orm import Session

from app.api.deps_context import get_current_context
from app.api.endpoints.auth import get_current_active_user
from app.api.hold_refusal import refuse_if_frozen
from app.db.base import get_db
from app.models.user import User
from app.services.access.request_context import RequestContext
from app.services.access.uuid_helpers import require_speaker_access
from app.services.speakers.speakers_profile_workflow import _get_media_file_uuid

logger = logging.getLogger(__name__)

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/{speaker_uuid}/confirm-gender", response_model=dict[str, Any])
def confirm_speaker_gender(
    speaker_uuid: str,
    gender: str = Query(..., description="Gender value: 'male' or 'female'"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, Any]:
    """Confirm or set the predicted gender for a speaker."""
    if gender not in ("male", "female"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Gender must be 'male' or 'female'",
        )

    # Tenant, quarantine (issue #908, finding C) and editor gate.
    speaker = require_speaker_access(
        db,
        speaker_uuid,
        current_user,
        organization_id=ctx.org_id,
        min_permission="editor",
        forbidden_detail="Requires editor permission",
        bypass=ctx.bypass,
    )
    refuse_if_frozen(db, speaker.media_file_id, actor=current_user, action="speaker_gender")

    speaker.predicted_gender = gender
    speaker.gender_confirmed_by_user = True

    # Captured before commit: the session default is `expire_on_commit=True`, so a
    # post-commit read of a relationship/column re-queries instead of reusing the
    # already-loaded value.
    speaker_uuid_str = str(speaker.uuid)
    media_file_uuid = _get_media_file_uuid(speaker, db)

    db.commit()

    from app.services.notifications.file_ws_event import send_ws_event_for_file
    from app.utils.websocket_notify import send_ws_event

    _gender_notification_data = {
        "media_file_id": media_file_uuid,
        "speaker_uuid": speaker_uuid_str,
        "reason": "gender_confirmed",
    }
    if media_file_uuid is not None:
        send_ws_event_for_file(
            current_user.id,
            "speaker_updated",
            _gender_notification_data,
            file_uuid=media_file_uuid,
            db=db,
        )
    else:
        send_ws_event(current_user.id, "speaker_updated", _gender_notification_data)

    return {
        "speaker_uuid": speaker_uuid_str,
        "predicted_gender": gender,
        "gender_confirmed_by_user": True,
    }


# --- Helper functions for verify_speaker_identification ---
