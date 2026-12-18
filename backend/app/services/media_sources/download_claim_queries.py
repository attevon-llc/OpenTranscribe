"""The two conditional UPDATEs that claim a playlist download: the repository layer.

Each is one statement whose WHERE decides who wins (issue #1159): the row lock the UPDATE takes
serialises two concurrent runs, and the second one sees the first's claim once it commits.
Neither commits; the caller commits BEFORE it sends the download.
"""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import BigInteger
from sqlalchemy import Text
from sqlalchemy import and_
from sqlalchemy import cast
from sqlalchemy import func
from sqlalchemy import literal
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app.models.media import FileStatus
from app.models.media import MediaFile
from app.services.media_sources.media_download_playlist import DOWNLOAD_DISPATCHED_KEY
from app.services.media_sources.media_download_playlist import DOWNLOAD_DUE_AT_KEY
from app.services.media_sources.media_download_playlist import DOWNLOAD_OPTIONS_KEY
from app.services.media_sources.media_download_playlist import DOWNLOAD_STARTED_KEY
from app.services.media_sources.media_download_playlist import DOWNLOAD_TASK_ID_KEY


def claim_playlist_dispatch(
    db: Session,
    media_file_id: int,
    *,
    countdown: int,
    task_id: str,
    options: dict[str, Any],
    previous_due_at: int | None = None,
    restart: bool = False,
) -> bool:
    """Claim a placeholder's download for sending, unless a run already did; True if this run did.

    The claim records the Celery task id every send of this download carries and when it is due.
    ``previous_due_at`` takes over the claim the health check found (only that claim, only while
    the file is still QUEUED); ``restart`` takes over a claim whose delivery started and was
    lost, under a NEW id, with the start mark taken off in the same UPDATE (a second start under
    the started id is turned away).
    """
    current = func.coalesce(MediaFile.metadata_raw, literal({}, JSONB))
    if previous_due_at is None:
        unclaimed = ~current.has_key(DOWNLOAD_DISPATCHED_KEY)
    else:
        unclaimed = and_(
            MediaFile.status == FileStatus.QUEUED,
            MediaFile.metadata_raw[DOWNLOAD_DUE_AT_KEY].astext.cast(BigInteger) == previous_due_at,
        )
    stamp = {
        DOWNLOAD_DISPATCHED_KEY: True,
        DOWNLOAD_TASK_ID_KEY: task_id,
        DOWNLOAD_DUE_AT_KEY: int(time.time()) + countdown,
        DOWNLOAD_OPTIONS_KEY: options,
    }
    kept = (
        current.op("-", return_type=JSONB)(cast(DOWNLOAD_STARTED_KEY, Text)) if restart else current
    )
    claim = (
        update(MediaFile)
        .where(MediaFile.id == media_file_id, unclaimed)
        .values(metadata_raw=kept.op("||", return_type=JSONB)(literal(stamp, JSONB)))
        .returning(MediaFile.id)
        .execution_options(synchronize_session=False)
    )
    return db.execute(claim).scalar_one_or_none() is not None


def start_claimed_download(db: Session, media_file_id: int, task_id: str) -> bool:
    """Mark the claimed download started: True for the one delivery under ``task_id`` that won.

    Only the first start under a claimed id succeeds; a second delivery of the same id finds the
    start mark and is turned away.
    """
    current = func.coalesce(MediaFile.metadata_raw, literal({}, JSONB))
    start = (
        update(MediaFile)
        .where(
            MediaFile.id == media_file_id,
            MediaFile.metadata_raw[DOWNLOAD_TASK_ID_KEY].astext == task_id,
            ~current.has_key(DOWNLOAD_STARTED_KEY),
        )
        .values(
            metadata_raw=current.op("||", return_type=JSONB)(
                literal({DOWNLOAD_STARTED_KEY: int(time.time())}, JSONB)
            )
        )
        .returning(MediaFile.id)
        .execution_options(synchronize_session=False)
    )
    return db.execute(start).scalar_one_or_none() is not None
