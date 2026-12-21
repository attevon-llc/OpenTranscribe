"""Every handler that stages a file status on a row it holds goes through ``set_media_file_status``.

``set_media_file_status`` is the file-status state machine's staged write (issue #1402, D-007):
the quarantine rule of ``update_media_file_status`` (issue #824) without its commit. A
quarantined file keeps showing ``QUARANTINED``; the status the pipeline reached goes to
``pre_quarantine_status`` so release restores it. Each site below used to assign
``media_file.status`` and so clobbered ``QUARANTINED``; each test plants a quarantined row,
drives the real site and checks the rule held.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock
from unittest.mock import patch
from uuid import uuid4

import pytest

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.services.files.file_status import set_media_file_status

pytestmark = pytest.mark.unit


def _quarantined(**fields: Any) -> MediaFile:
    return MediaFile(
        id=11,
        status=FileStatus.QUARANTINED,
        is_quarantined=True,
        pre_quarantine_status=FileStatus.ERROR.value,
        **fields,
    )


def _assert_kept_quarantined(media_file: MediaFile, reached: FileStatus) -> None:
    assert media_file.status == FileStatus.QUARANTINED
    assert media_file.pre_quarantine_status == reached.value


# ---- the transition itself ------------------------------------------------------------------


def test_a_free_file_takes_the_new_status() -> None:
    media_file = MediaFile(id=1, status=FileStatus.ERROR, is_quarantined=False)
    set_media_file_status(media_file, FileStatus.PENDING)
    assert media_file.status == FileStatus.PENDING
    assert media_file.pre_quarantine_status is None


def test_a_quarantined_file_keeps_quarantined_and_records_the_new_status() -> None:
    media_file = _quarantined()
    set_media_file_status(media_file, FileStatus.PENDING)
    assert media_file.status == FileStatus.QUARANTINED
    assert media_file.pre_quarantine_status == FileStatus.PENDING.value


# ---- the sites ------------------------------------------------------------------------------


def test_cancel_without_a_cooperative_flag_respects_quarantine() -> None:
    from app.services.jobs import task_cancel

    media_file = _quarantined(active_task_id="t-1")
    with patch.object(task_cancel.task_row_queries, "get_task", return_value=None):
        task_cancel._finalize_unconfirmed_cancellation(MagicMock(), media_file, "t-1")

    _assert_kept_quarantined(media_file, FileStatus.CANCELLED)
    assert media_file.active_task_id is None


def test_a_staged_url_download_respects_quarantine() -> None:
    from app.services.media_sources.media_download_staging import apply_download_to_media_file

    media_file = _quarantined()
    staged = {
        "media_info": {"title": "t"},
        "technical_metadata": {},
        "media_metadata": {},
        "original_filename": "t.mp4",
        "storage_path": "media/x.mp4",
        "file_size": 10,
        "thumbnail_path": None,
        "imohash_value": None,
    }
    apply_download_to_media_file(media_file, staged, source_url="https://example.invalid/v")

    _assert_kept_quarantined(media_file, FileStatus.PENDING)
    assert media_file.storage_path == "media/x.mp4"


def test_restarting_an_orphaned_file_respects_quarantine() -> None:
    from app.services.jobs import stuck_file_recovery

    media_file = _quarantined(uuid=uuid4(), active_task_id="t-1")
    with patch.object(stuck_file_recovery, "_start_transcription_task") as start:
        assert stuck_file_recovery._recover_orphaned_file(MagicMock(), media_file) is True

    _assert_kept_quarantined(media_file, FileStatus.PENDING)
    start.assert_called_once()


def test_a_stuck_file_without_a_transcript_is_marked_orphaned_through_the_machine() -> None:
    """A quarantined file never reaches this site (D-046: ``recover_stuck_file`` refuses it first,
    ``tests/unit/jobs/test_quarantine_recovery_exclusion.py``), so the site is driven with the
    file it does see, and the transition it takes is checked by name: a direct
    ``media_file.status =`` here would land the same ORPHANED on a free file and pass otherwise.
    """
    from app.services.jobs import stuck_file_recovery

    media_file = MediaFile(
        id=11,
        status=FileStatus.PROCESSING,
        is_quarantined=False,
        transcript_segments=[],
        recovery_attempts=0,
    )
    with (
        patch.object(stuck_file_recovery, "get_refreshed_object", return_value=media_file),
        patch.object(stuck_file_recovery, "_update_recovery_tracking"),
        patch.object(
            stuck_file_recovery, "set_media_file_status", wraps=set_media_file_status
        ) as staged,
    ):
        assert stuck_file_recovery.recover_stuck_file(MagicMock(), 11) is True

    staged.assert_called_once_with(media_file, FileStatus.ORPHANED)
    assert media_file.status == FileStatus.ORPHANED
    assert media_file.force_delete_eligible is True


def test_re_importing_a_transcript_onto_a_quarantined_row_respects_quarantine() -> None:
    from app.services.transcript_import import writer

    existing = _quarantined(storage_path="imports/11.json")
    with patch.object(writer, "media_file_by_uuid", return_value=existing):
        media_file, action = writer.upsert_media_file(
            MagicMock(),
            file_uuid=uuid4(),
            user_id=1,
            filename="talk.vtt",
            title="talk",
            language="en",
            content_type="text/vtt",
            duration=1.0,
            metadata_important={},
            storage_path_for=lambda file_id: f"imports/{file_id}.json",
        )

    assert action == "updated"
    _assert_kept_quarantined(media_file, FileStatus.COMPLETED)


def test_an_upload_onto_an_existing_quarantined_row_is_refused_and_writes_no_status() -> None:
    """D-046 (owner ruling 2026-12-21): the bytes would replace a quarantined file's recording,
    so the site refuses before its status write; the recorded status is left as it was."""
    from app.api.endpoints.files import upload
    from app.services.takedown.takedown_refusal import FileUnderTakedownError

    existing = _quarantined()
    user = MagicMock(id=1)
    with (
        patch.object(upload, "get_owned_file_by_uuid", return_value=existing),
        pytest.raises(FileUnderTakedownError),
    ):
        upload._get_or_create_file_record(MagicMock(), MagicMock(), user, 10, "uuid-x")

    _assert_kept_quarantined(existing, FileStatus.ERROR)
