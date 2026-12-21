"""No recovery sweep picks up a file under takedown (D-046).

A quarantined file keeps ``status = QUARANTINED`` (``takedown_service.apply_processing_status``),
which no sweep selects. A row an older direct status write knocked out of ``QUARANTINED``
(``is_quarantined`` true, ``status`` PROCESSING, PENDING, ERROR ...) was still read as stuck,
failed, abandoned or missing its post-transcription results, so every sweep re-dispatched it, and
the abandoned-file and stuck-download resets deleted its transcript (the takedown's evidence).
The selectors now leave out ``is_quarantined`` itself, whatever ``status`` says.

Each selector is driven against the same file twice: quarantined (left out) and not (the
control that proves the selector would otherwise return it). Real Postgres.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.core.task_config import RECOVERY_SWEEP_BATCH_SIZE
from app.models.media import MediaFile
from app.services.jobs import file_job_queries
from app.services.jobs.stuck_file_recovery import check_for_stuck_files
from app.services.jobs.stuck_file_recovery import recover_stuck_file
from app.services.jobs.task_detection_errors import UNRECOVERABLE_DOWNLOAD_ERRORS
from app.services.jobs.task_detection_service import TaskDetectionService
from app.services.media_sources.media_download_playlist import DOWNLOAD_DUE_AT_KEY
from app.services.media_sources.media_download_playlist import DOWNLOAD_STARTED_KEY
from app.services.media_sources.media_download_playlist import DOWNLOAD_TASK_ID_KEY
from app.services.takedown.takedown_refusal import FileUnderTakedownError
from app.utils.error_classification import ErrorCategory
from tests.fixtures.media_rows import add_media_file

pytestmark = pytest.mark.unit

OLD = datetime.now(UTC) - timedelta(hours=5)


def _ids(files) -> set[int]:
    return {int(f.id) for f in files}


def _detect() -> TaskDetectionService:
    return TaskDetectionService()


def _retriable(db: Session) -> set[int]:
    youtube, transcription = _detect().identify_retriable_error_files_split(db)
    return _ids(youtube) | _ids(transcription)


#: name -> (the columns that make the file a candidate of that selector, the selector).
SELECTORS: dict[str, tuple[dict[str, Any], Callable[[Session], set[int]]]] = {
    "stuck_scan_processing": (
        {"status": FileStatus.PROCESSING},
        lambda db: set(check_for_stuck_files(db, 0.001, repair=False)),
    ),
    "stuck_scan_pending": (
        {"status": FileStatus.PENDING},
        lambda db: set(check_for_stuck_files(db, 0.001, repair=False)),
    ),
    "stuck_scan_error": (
        {"status": FileStatus.ERROR, "retry_count": 0},
        lambda db: set(check_for_stuck_files(db, 0.001, repair=False)),
    ),
    "stuck_scan_orphaned": (
        {"status": FileStatus.ORPHANED},
        lambda db: set(check_for_stuck_files(db, 0.001, repair=False)),
    ),
    "stuck_without_celery_tasks": (
        {"status": FileStatus.PROCESSING},
        lambda db: _ids(_detect().identify_stuck_files_without_active_celery_tasks(db)),
    ),
    "abandoned": (
        {"status": FileStatus.PROCESSING},
        lambda db: _ids(_detect().identify_abandoned_files(db)[0]),
    ),
    "processing_without_tasks": (
        {"status": FileStatus.PROCESSING},
        lambda db: _ids(_detect()._find_processing_files_without_tasks(db)),
    ),
    "stale_pending": (
        {"status": FileStatus.PENDING},
        lambda db: _ids(_detect()._find_stale_pending_files(db)),
    ),
    "user_problem_files": (
        {"status": FileStatus.PROCESSING},
        lambda db: _ids(_detect().find_user_problem_files(db)),
    ),
    "downloading": (
        {"status": FileStatus.DOWNLOADING},
        lambda db: _ids(file_job_queries.downloading_files(db, limit=RECOVERY_SWEEP_BATCH_SIZE)),
    ),
    "stranded_playlist_claim": (
        {
            "status": FileStatus.QUEUED,
            "storage_path": "",
            "file_size": 0,
            "metadata_raw": {DOWNLOAD_TASK_ID_KEY: "claim", DOWNLOAD_DUE_AT_KEY: 0},
        },
        lambda db: _ids(
            file_job_queries.stranded_playlist_claims(
                db, 10**10, DOWNLOAD_DUE_AT_KEY, DOWNLOAD_STARTED_KEY, DOWNLOAD_TASK_ID_KEY
            )
        ),
    ),
    "oom_error": (
        {
            "status": FileStatus.ERROR,
            "error_category": ErrorCategory.GPU_OOM.value,
            "retry_count": 0,
        },
        lambda db: _ids(_detect().identify_oom_error_files(db)),
    ),
    "retriable_error": (
        {
            "status": FileStatus.ERROR,
            "error_category": ErrorCategory.NETWORK_ERROR.value,
            "retry_count": 0,
        },
        _retriable,
    ),
    "pending_download_error": (
        {
            "status": FileStatus.PENDING,
            "storage_path": "",
            "file_size": 0,
            "last_error_message": "This video requires sign-in",
        },
        lambda db: _ids(_detect().identify_stuck_pending_download_files(db)),
    ),
    "post_transcription_candidates": (
        {"status": FileStatus.COMPLETED},
        lambda db: {
            int(row.id)
            for row in file_job_queries.completed_files_matured(db, datetime.now(UTC), 10_000)
        },
    ),
}


def _candidate(db: Session, owner_id: int, selector: str, *, quarantined: bool) -> MediaFile:
    """A file that ``selector`` would pick, under takedown or not, its status left as found."""
    columns: dict[str, Any] = {
        "file_size": 5000,
        "upload_time": OLD,
        "task_last_update": OLD,
        "completed_at": OLD,
        **SELECTORS[selector][0],
        "is_quarantined": quarantined,
    }
    return add_media_file(db, owner_id, prefix="d046", commit=False, **columns)


def test_every_unrecoverable_download_error_matches_the_fixture():
    """The pending-download fixture's message is one the selector really matches."""
    message = str(SELECTORS["pending_download_error"][0]["last_error_message"]).lower()
    assert any(pattern in message for pattern in UNRECOVERABLE_DOWNLOAD_ERRORS)


@pytest.mark.parametrize("selector", SELECTORS)
def test_a_quarantined_file_is_not_picked_whatever_its_status(db_session, normal_user, selector):
    row = _candidate(db_session, normal_user.id, selector, quarantined=True)

    assert row.status == SELECTORS[selector][0]["status"]
    assert row.id not in SELECTORS[selector][1](db_session)


@pytest.mark.parametrize("selector", SELECTORS)
def test_the_same_file_is_picked_when_not_quarantined(db_session, normal_user, selector):
    """Control: the selector does return this file; only the takedown kept it out."""
    row = _candidate(db_session, normal_user.id, selector, quarantined=False)

    assert row.id in SELECTORS[selector][1](db_session)


@pytest.fixture
def dispatched(monkeypatch) -> list[str]:
    """The file uuids the recovery dispatched, recorded instead of published to a broker."""
    calls: list[str] = []

    def _dispatch(file_uuid: str, **_options: Any) -> str:
        calls.append(file_uuid)
        return "task"

    monkeypatch.setattr(
        "app.services.transcription.pipeline_dispatch.dispatch_transcription_pipeline", _dispatch
    )
    monkeypatch.delenv("SKIP_CELERY", raising=False)
    return calls


def test_recovering_a_quarantined_file_dispatches_nothing_and_keeps_its_transcript_state(
    db_session, normal_user, dispatched
):
    """The one-file recovery (the admin "recover stuck" routes) re-reads the row and refuses it.

    The scan and the recovery are separate reads: a takedown landing between them must not
    let the recovery dispatch the file or reset it (the ERROR branch deletes the transcript).
    """
    pending = _candidate(db_session, normal_user.id, "stuck_scan_pending", quarantined=True)
    failed = _candidate(db_session, normal_user.id, "stuck_scan_error", quarantined=True)
    db_session.commit()

    with pytest.raises(FileUnderTakedownError):
        recover_stuck_file(db_session, int(pending.id))
    with pytest.raises(FileUnderTakedownError):
        recover_stuck_file(db_session, int(failed.id))

    assert dispatched == []
    db_session.expire_all()
    assert db_session.get(MediaFile, failed.id).retry_count == 0
    assert db_session.get(MediaFile, pending.id).status == FileStatus.PENDING


def test_recovering_the_same_file_when_not_quarantined_dispatches_it(
    db_session, normal_user, dispatched
):
    """Control for the test above: the stub records a real dispatch."""
    pending = _candidate(db_session, normal_user.id, "stuck_scan_pending", quarantined=False)
    db_session.commit()

    assert recover_stuck_file(db_session, int(pending.id)) is True
    assert dispatched == [str(pending.uuid)]
