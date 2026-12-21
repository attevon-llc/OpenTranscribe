"""The assembly task's decisions (issue #69): what it assembles, attaches, deletes and dispatches.

No storage and no database: the queries and the storage step are recorders, so what is asserted
is the order and the outcome. The queries run against Postgres in ``test_live_finalise.py`` and
``test_live_sweeper.py``.
"""

from __future__ import annotations

import contextlib
import uuid as uuid_pkg

import pytest

from app.core.exceptions import StorageUnavailableError
from app.engine_client.errors import EngineMediaError
from app.engine_client.errors import EngineUnavailableError
from app.services.live import archive_assembly as aa
from app.services.live import assembly_queries as aq
from app.services.live import assembly_run as run_mod
from app.services.live.archive_keys import archive_key
from app.services.transcription.error_categorization_service import LIVE_RECORDING_FAILED_MESSAGE

pytestmark = pytest.mark.unit

FILE = "0b2c9f64-8a5d-4f0e-9a41-6f1b2f3c4d5e"
SESSION = str(uuid_pkg.UUID(int=7))
KEY = archive_key(FILE)


@contextlib.contextmanager
def _factory():
    yield object()


def _target(**kw) -> aq.AssemblyTarget:
    base = {
        "session_id": 1,
        "media_file_id": 2,
        "file_uuid": FILE,
        "user_id": 9,
        "state": "ended",
        "end_reason": "client_stop",
        "storage_path": "",
        "archive": aa.EngineReport(100, 2, "h", (), True).as_json(),
    }
    return aq.AssemblyTarget(**{**base, **kw})


class _Rig:
    def __init__(self, monkeypatch, target, *, attach: bool = True) -> None:
        self.events: list[str] = []
        self.merged: list[dict] = []
        self.dispatched: list[str] = []
        self.failed: list[str] = []
        self.notified: list[tuple[int, int, str]] = []
        self.result: aa.AssembledArchive | Exception = aa.AssembledArchive(
            KEY, 244, "h", 100, (), True
        )
        monkeypatch.setattr(aq, "assembly_target", lambda db, u: target)
        monkeypatch.setattr(
            aq, "attach_assembled", lambda db, f, k, s, t: self._attach(attach, k, s, t)
        )
        monkeypatch.setattr(aq, "merge_archive", lambda db, i, fields: self.merged.append(fields))
        monkeypatch.setattr(
            aq,
            "mark_file_failed",
            lambda db, file_id, message, category: self.failed.append(message),
        )
        monkeypatch.setattr(run_mod.archive_recovery, "discard_parts", self._discard("parts"))
        monkeypatch.setattr(
            run_mod.archive_recovery, "discard_engine_archive", self._discard("everything")
        )

    def _attach(self, ok: bool, key: str, size: int, content_type: str) -> bool:
        self.events.append(f"attach:{ok}:{key}:{size}:{content_type}")
        return ok

    def _discard(self, what: str):
        return lambda file_uuid: self.events.append(f"discard_{what}")

    def assemble(self, file_uuid, report):
        self.events.append("assemble")
        self.report = report
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def delete(self, file_uuid, result):
        self.events.append("delete_parts")

    def _dispatch(self, file_uuid: str) -> str:
        self.dispatched.append(file_uuid)
        return "task"

    def _notify(self, user_id: int, file_id: int, message: str) -> None:
        self.notified.append((user_id, file_id, message))

    def run(self) -> str:
        return run_mod.run(
            _factory,
            SESSION,
            self._dispatch,
            self._notify,
            assemble=self.assemble,
            delete_parts=self.delete,
        )


def test_the_recording_is_attached_then_the_parts_deleted_then_the_batch_pass_started(
    monkeypatch,
) -> None:
    rig = _Rig(monkeypatch, _target())
    assert rig.run() == run_mod.ASSEMBLED
    assert rig.events == ["assemble", f"attach:True:{KEY}:244:audio/flac", "delete_parts"]
    assert rig.dispatched == [FILE]
    assert rig.report == aa.EngineReport(100, 2, "h", (), True)
    assert rig.merged[0] == {
        "object_key": KEY,
        "bytes": 244,
        "pcm_sha256": "h",
        "holes_filled": [],
        "complete": True,
    }
    assert rig.merged[-1] == {"dispatched": True}


def test_a_retry_after_the_batch_pass_started_does_not_start_it_again(monkeypatch) -> None:
    done = {**aa.EngineReport(100, 2, "h", (), True).as_json(), "dispatched": True}
    rig = _Rig(monkeypatch, _target(storage_path=KEY, archive=done))
    rig.result = aa.AssembledArchive(KEY, 244, "", 100)
    assert rig.run() == run_mod.ASSEMBLED
    assert rig.dispatched == []
    assert rig.merged == [{"object_key": KEY, "bytes": 244}]


def test_a_session_still_being_recorded_is_left_alone(monkeypatch) -> None:
    rig = _Rig(monkeypatch, _target(state="open"))
    assert rig.run() == run_mod.NOT_READY
    assert rig.events == []


def test_a_session_whose_file_is_gone_is_a_no_op(monkeypatch) -> None:
    rig = _Rig(monkeypatch, None)
    assert rig.run() == run_mod.GONE
    assert rig.events == []


def test_a_file_that_got_the_browsers_backup_is_not_touched_and_its_parts_go(
    monkeypatch,
) -> None:
    rig = _Rig(monkeypatch, _target(storage_path="user_1/file_2/backup.webm"))
    assert rig.run() == run_mod.SUPERSEDED
    assert rig.events == ["discard_parts"]
    assert rig.dispatched == []


def test_a_backup_that_wins_the_race_after_assembly_discards_what_was_assembled(
    monkeypatch,
) -> None:
    rig = _Rig(monkeypatch, _target(), attach=False)
    assert rig.run() == run_mod.SUPERSEDED
    assert rig.events[-1] == "discard_everything"
    assert rig.dispatched == [] and "delete_parts" not in rig.events


def test_no_audio_starts_no_batch_pass_and_says_the_recording_is_lost(monkeypatch) -> None:
    rig = _Rig(monkeypatch, _target())
    rig.result = aa.NothingToAssembleError("none")
    assert rig.run() == run_mod.NO_AUDIO
    assert rig.dispatched == []
    assert rig.failed == [LIVE_RECORDING_FAILED_MESSAGE]
    assert rig.notified == [(9, 2, LIVE_RECORDING_FAILED_MESSAGE)]


def test_corrupt_segments_are_recorded_and_not_retried(monkeypatch) -> None:
    rig = _Rig(monkeypatch, _target())
    rig.result = aa.AssemblyError("overlap")
    assert rig.run() == run_mod.REFUSED
    assert rig.merged == [{"assembly_error": True}]
    assert rig.dispatched == []


def test_a_refused_assembly_takes_the_file_out_of_processing_and_tells_its_owner(
    monkeypatch,
) -> None:
    rig = _Rig(monkeypatch, _target())
    rig.result = aa.AssemblyError("over the WAV size limit")
    assert rig.run() == run_mod.REFUSED
    assert rig.failed == [LIVE_RECORDING_FAILED_MESSAGE]
    assert rig.notified == [(9, 2, LIVE_RECORDING_FAILED_MESSAGE)]
    assert "over the WAV" not in " ".join([*rig.failed, *(m for _, _, m in rig.notified)])


def test_a_work_file_the_engine_cannot_decode_is_a_refusal_not_a_retry(monkeypatch) -> None:
    rig = _Rig(monkeypatch, _target())
    rig.result = EngineMediaError("undecodable", status="INVALID_ARGUMENT")
    assert rig.run() == run_mod.REFUSED
    assert rig.dispatched == [] and rig.failed == [LIVE_RECORDING_FAILED_MESSAGE]


def test_an_engine_that_cannot_encode_now_leaves_the_file_for_the_retry(monkeypatch) -> None:
    rig = _Rig(monkeypatch, _target())
    rig.result = EngineUnavailableError("draining", status="UNAVAILABLE")
    with pytest.raises(EngineUnavailableError):
        rig.run()
    assert rig.failed == [] and rig.dispatched == []


def test_a_notification_that_cannot_be_sent_does_not_undo_the_failure(monkeypatch) -> None:
    rig = _Rig(monkeypatch, _target())
    rig.result = aa.AssemblyError("overlap")

    def broken(user_id: int, file_id: int, message: str) -> None:
        raise RuntimeError("websocket down")

    result = run_mod.run(
        _factory, SESSION, rig._dispatch, broken, assemble=rig.assemble, delete_parts=rig.delete
    )
    assert result == run_mod.REFUSED
    assert rig.failed == [LIVE_RECORDING_FAILED_MESSAGE]


def test_a_storage_outage_does_not_mark_the_file_failed(monkeypatch) -> None:
    rig = _Rig(monkeypatch, _target())
    rig.result = StorageUnavailableError("down")
    with pytest.raises(StorageUnavailableError):
        rig.run()
    assert rig.failed == [] and rig.notified == []


def test_a_storage_outage_propagates_so_the_task_retries(monkeypatch) -> None:
    rig = _Rig(monkeypatch, _target())
    rig.result = StorageUnavailableError("down")
    with pytest.raises(StorageUnavailableError):
        rig.run()
    assert rig.dispatched == [] and rig.merged == []


def test_a_failed_parts_delete_does_not_stop_the_batch_pass(monkeypatch) -> None:
    rig = _Rig(monkeypatch, _target())

    def refuse(file_uuid, result):
        raise StorageUnavailableError("down")

    result = run_mod.run(
        _factory,
        SESSION,
        rig._dispatch,
        rig._notify,
        assemble=rig.assemble,
        delete_parts=refuse,
    )
    assert result == run_mod.ASSEMBLED and rig.dispatched == [FILE]


def test_a_file_under_takedown_is_not_assembled_and_keeps_its_parts(monkeypatch) -> None:
    """D-046: no new recording object (it would carry no quarantine tag) and no batch pass; the
    parts stay for the release, which queues the assembly again."""
    rig = _Rig(monkeypatch, _target(quarantined=True))

    assert rig.run() == run_mod.UNDER_TAKEDOWN
    assert rig.events == []
    assert rig.dispatched == [] and rig.merged == [] and rig.failed == []


def test_a_trashed_file_is_not_assembled_and_keeps_its_parts(monkeypatch) -> None:
    """Owner ruling 2026-12-21: a trashed live recording is neither assembled nor transcribed;
    the parts stay, and the restore (or the re-dispatch sweep after it) queues the assembly."""
    rig = _Rig(monkeypatch, _target(trashed=True))

    assert rig.run() == run_mod.IN_TRASH
    assert rig.events == []
    assert rig.dispatched == [] and rig.merged == [] and rig.failed == []
