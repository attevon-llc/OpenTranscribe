"""A watch-source tracking row's ``status`` moves only through ``set_watch_file_status``.

The module is the row's state machine (issue #1402, D-007): it refuses a value outside
``WatchFileStatus`` (the vocabulary the API filters, counts and retry rule read) and logs each
move. Each site test drives the real code and checks the move was logged, so a site that goes
back to assigning ``row.status`` fails here as well as in the ``check_status_writes`` ratchet.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest

from app.models.watch_source import WatchSourceFile
from app.schemas.watch_source import WatchFileStatus
from app.services.watch_sources import file_row_status
from app.services.watch_sources import processing

pytestmark = pytest.mark.unit

MACHINE = file_row_status.__name__


def _row(status: str = "importing") -> WatchSourceFile:
    return WatchSourceFile(id=4, status=status, retry_count=0)


def _moves(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == MACHINE]


@pytest.fixture
def machine_log(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    caplog.set_level(logging.DEBUG, logger=MACHINE)
    return caplog


def test_a_value_outside_the_vocabulary_is_refused_and_the_row_is_untouched() -> None:
    row = _row()
    bogus: Any = "skipped_bogus"
    with pytest.raises(ValueError, match="skipped_bogus"):
        file_row_status.set_watch_file_status(row, bogus)
    assert row.status == "importing"


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("duplicate_same_source", WatchFileStatus.SKIPPED_DUPLICATE),
        ("duplicate_other_source", WatchFileStatus.SKIPPED_DUPLICATE),
        ("duplicate_existing", WatchFileStatus.SKIPPED_DUPLICATE),
        ("too_old", WatchFileStatus.SKIPPED_OLD),
        ("invalid_type", WatchFileStatus.SKIPPED_INVALID),
        ("validation_failed", WatchFileStatus.SKIPPED_INVALID),
        ("too_large", WatchFileStatus.SKIPPED_INVALID),
    ],
)
def test_every_skip_reason_maps_to_a_known_status(reason: str, expected: WatchFileStatus) -> None:
    assert file_row_status.skip_status_for(reason) is expected


def test_a_skip_reason_with_no_status_is_refused() -> None:
    with pytest.raises(ValueError, match="skipped_mystery"):
        file_row_status.skip_status_for("mystery")


def test_a_skip_is_recorded_through_the_machine(machine_log) -> None:
    row = _row()
    processing._mark_skipped(MagicMock(), row, "duplicate_existing", media_file_id=9)

    assert _moves(machine_log) == ["Watch file 4 state change: importing -> skipped_duplicate"]
    assert (row.status, row.skip_reason, row.media_file_id) == (
        "skipped_duplicate",
        "duplicate_existing",
        9,
    )


def test_an_import_error_is_recorded_through_the_machine(machine_log) -> None:
    row = _row("downloading")

    @contextmanager
    def _scope():
        yield MagicMock()

    with (
        patch("app.db.session_utils.session_scope", _scope),
        patch.object(processing, "find_tracked_file_by_path", return_value=row),
    ):
        processing._record_error(1, "/watch/a.mp4", "boom")

    assert _moves(machine_log) == ["Watch file 4 state change: downloading -> error"]
    assert (row.error_message, row.retry_count) == ("boom", 1)


def test_an_owner_who_left_the_org_errors_the_row_through_the_machine(
    machine_log, tmp_path: Path
) -> None:
    media = tmp_path / "a.mp4"
    media.write_bytes(b"x")
    row = _row()
    with patch.object(processing, "disable_if_owner_left_org", return_value=True):
        result = processing.ingest_prepared_file(
            MagicMock(), MagicMock(), str(media), filename="a.mp4", row=row
        )

    assert result is row
    assert _moves(machine_log) == ["Watch file 4 state change: importing -> error"]
    assert row.error_message == processing.OWNER_LEFT_ORG_MESSAGE
