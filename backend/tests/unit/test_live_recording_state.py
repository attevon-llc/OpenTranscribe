"""What a finished live session says about its recording, and when the browser's backup may
replace it (issue #69, owner decision O-4).

Pure: the archive document, the file's path and status in, a verdict out. The recover flow itself
(``recovery.prepare`` / ``finish``) runs against Postgres in ``test_live_session_api.py``.
"""

from __future__ import annotations

import pytest

from app.models.media import FileStatus
from app.services.live import recording_state as rs
from app.services.live.archive_keys import archive_key
from app.services.live.archive_keys import wav_archive_key

pytestmark = pytest.mark.unit

FILE = "0b2c9f64-8a5d-4f0e-9a41-6f1b2f3c4d5e"
OWN = archive_key(FILE)
COMPLETE = {"layout": "segments", "complete": True, "holes": []}


def test_a_whole_archive_is_complete() -> None:
    assert not rs.is_incomplete(COMPLETE)
    assert rs.missing_seconds(COMPLETE) is None


def test_a_legacy_or_absent_archive_is_not_called_incomplete() -> None:
    assert not rs.is_incomplete({"object_key": OWN, "bytes": 5, "sha256": "x"})
    assert not rs.is_incomplete(None)


@pytest.mark.parametrize(
    "archive",
    [
        {"layout": "segments", "complete": False, "holes": []},
        {"layout": "segments", "complete": True, "holes": [[0, 16000]]},
        {"layout": "segments", "complete": True, "holes_filled": [[0, 16000]]},
        {"layout": "segments", "assembly_error": True},
    ],
    ids=["engine says incomplete", "hole reported", "hole filled", "assembly refused"],
)
def test_holes_an_engine_verdict_or_a_refused_assembly_make_it_incomplete(archive) -> None:
    assert rs.is_incomplete(archive)


def test_the_missing_time_is_the_holes_in_seconds() -> None:
    archive = {"layout": "segments", "holes": [[0, 16000], [64000, 8000]]}
    assert rs.missing_seconds(archive) == pytest.approx(1.5)


def test_filled_holes_are_what_the_recording_really_lacks() -> None:
    archive = {"holes": [[0, 16000]], "holes_filled": [[0, 16000], [32000, 16000]]}
    assert rs.missing_seconds(archive) == pytest.approx(2.0)


def test_an_earlier_wav_recording_of_the_engine_is_still_its_own() -> None:
    assert _ok(path=wav_archive_key(FILE))
    assert not _ok(path=f"live/{FILE}/audio.mp3")


def _ok(state="ended", path=OWN, archive=None, status=FileStatus.COMPLETED) -> bool:
    return rs.recoverable(
        state, path, FILE, archive or {"layout": "segments", "holes": [[0, 1]]}, status
    )


def test_a_session_that_ended_with_no_recording_is_recoverable_as_before() -> None:
    assert _ok(path="")
    assert _ok(state="abandoned", path="", archive=COMPLETE, status=FileStatus.ERROR)


def test_an_incomplete_engine_recording_may_be_replaced_once_the_file_is_idle() -> None:
    assert _ok(status=FileStatus.COMPLETED)
    assert _ok(status=FileStatus.ERROR)


def test_a_recording_the_batch_pass_is_still_reading_is_not_replaced() -> None:
    assert not _ok(status=FileStatus.PROCESSING)
    assert not _ok(status=FileStatus.PENDING)


def test_a_complete_recording_is_never_replaced() -> None:
    assert not _ok(archive=COMPLETE)


def test_only_the_engines_own_recording_is_replaced() -> None:
    assert not _ok(path="user_1/file_2/backup.webm")


def test_the_states_of_a_session_still_on_the_engine_are_unchanged() -> None:
    assert _ok(state="open", path="")
    assert _ok(state="ending", path="")
    assert not _ok(state="minted", path="")
    assert not _ok(state="recovered", path="")


_WHOLE_REPORT = {"layout": "segments", "segments": 12, "complete": True, "holes": []}


@pytest.mark.parametrize(
    ("state", "reason", "path", "archive", "expected"),
    [
        ("ended", "client_stop", "", _WHOLE_REPORT, True),
        ("abandoned", None, "", {"layout": "segments", "segments": None}, True),
        ("ended", "client_stop", OWN, _WHOLE_REPORT, False),
        ("open", None, "", _WHOLE_REPORT, False),
        ("ended", "revoked", "", _WHOLE_REPORT, False),
        ("ended", "client_stop", "", {**_WHOLE_REPORT, "segments": 0}, False),
        ("ended", "client_stop", "", {**_WHOLE_REPORT, "assembly_error": True}, False),
        ("ended", "client_stop", "", {"object_key": "x", "bytes": 1}, False),
        ("ended", "client_stop", "", None, False),
    ],
    ids=[
        "ended, parts to assemble",
        "abandoned, report unknown",
        "recording attached",
        "still on the engine",
        "revoked",
        "engine wrote no segment",
        "assembly refused",
        "legacy archive",
        "no archive",
    ],
)
def test_a_recording_is_being_assembled_only_between_the_end_and_its_attachment(
    state, reason, path, archive, expected
) -> None:
    assert rs.is_assembling(state, reason, path, archive) is expected
