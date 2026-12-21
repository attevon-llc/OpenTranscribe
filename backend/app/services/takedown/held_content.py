"""Content a writer stored for a file that was taken down while it was being written (D-046).

A legacy live engine's multipart upload and a URL download both put a new object at the file's
path after its takedown may have committed. ``quarantine_file`` tagged the objects the file had
then, so the new one carries no quarantine tag and an issued URL could play it; and the batch
pass the writer would start next is work on a file under takedown.

:func:`hold_stored_content` is what such a writer calls after its commit and before it dispatches:
for a quarantined file it makes storage match the takedown and records the file ``PENDING``
(through the guarded status write, so it keeps showing ``QUARANTINED``), which is what
``release_restart`` starts on release. A file that is not under takedown is left alone.
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.services.files.file_route_queries import get_file_by_id
from app.services.files.file_status import update_media_file_status
from app.services.takedown.media_revocation import MediaSnapshot
from app.services.takedown.media_revocation import settle_file
from app.services.takedown.takedown_processing_hold import is_under_takedown
from app.services.takedown.takedown_record_queries import is_quarantined

logger = logging.getLogger(__name__)


def hold_stored_content(db: Session, file_id: int) -> bool:
    """Hold back the work on a just-stored object of a file under takedown.

    Commits the status write, then settles the object tags with no transaction open.

    Returns:
        True when the file is under takedown: the caller must not start the batch pass.
    """
    media_file = get_file_by_id(db, file_id)
    if not is_under_takedown(media_file):
        return False
    update_media_file_status(db, file_id, FileStatus.PENDING)
    snapshot = MediaSnapshot.of(media_file)
    db.commit()

    def _read() -> bool:
        try:
            return is_quarantined(db, file_id)
        finally:
            db.commit()

    report = settle_file(snapshot, _read)
    if not report.complete:
        logger.error(
            f"File {file_id} is under takedown, but its new object's quarantine tag could not be "
            f"confirmed ({report.reason}); an issued URL may still play it"
        )
    logger.info(f"File {file_id} is under takedown: its batch pass waits for the release")
    return True
