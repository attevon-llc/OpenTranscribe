"""The live gallery's ``file_created`` WebSocket event for a file that appeared without an upload.

A file the browser did not upload itself (a watch-folder import, an imported transcript, a URL or
playlist download) reaches the open gallery only through this event; every emitter goes through
``notify_file_created`` so the payload has one shape. The gallery keys its rows on ``file.uuid``. Published through ``send_ws_event_for_file``, which
withholds it for a quarantined file (issue #908). Best-effort: the file already exists, so a
failed notification is logged, never raised.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from app.models.media import MediaFile
from app.services.files.formatting_service import FormattingService
from app.services.notifications.file_ws_event import send_ws_event_for_file

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


def notify_file_created(user_id: int, media_file: MediaFile, db: Session | None = None) -> None:
    """Tell ``user_id``'s open gallery that ``media_file`` exists.

    ``db`` is the request's session when an endpoint emits the event; a task passes none.
    """
    try:
        file_data = {
            "uuid": str(media_file.uuid),
            "filename": str(media_file.filename),
            "status": media_file.status.value if media_file.status else "processing",
            "display_status": FormattingService.format_status(media_file.status)
            if media_file.status
            else "Processing",
            "content_type": str(media_file.content_type),
            "file_size": int(media_file.file_size) if media_file.file_size else 0,
            "title": str(media_file.title) if media_file.title else None,
            "author": str(media_file.author) if media_file.author else None,
            "duration": float(media_file.duration) if media_file.duration else None,
            "upload_time": media_file.upload_time.isoformat() if media_file.upload_time else None,
        }
        send_ws_event_for_file(
            user_id,
            "file_created",
            {"file_id": str(media_file.uuid), "file": file_data},
            file_uuid=media_file.uuid,
            db=db,
        )
    except Exception:  # notification boundary: the file already exists
        logger.warning("file_created WS notify failed for %s", media_file.id, exc_info=True)
