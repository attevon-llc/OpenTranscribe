"""The service-layer backstops that keep a file under takedown from new content or a batch pass.

The routes refuse first (``tests/api/test_takedown_content_refusals.py``); these are the doors a
caller that did not refuse still has to pass (D-046, owner ruling 2026-12-21):

* ``reset_file_for_retry`` never deletes a quarantined file's transcript;
* the dispatchers' pre-dispatch gate refuses a quarantined file and writes nothing;
* the live backup recovery refuses before any byte is stored;
* the URL download stands down for a quarantined placeholder;
* a writer that stored an object after the takedown (a legacy engine's whole archive, a
  finished download) tags it and starts no batch pass; the file is left PENDING for release.

Each refusal is paired with the same call on a file that is not quarantined.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.transcript_segment import TranscriptSegment
from app.services.live.archive_assembly import EngineReport
from app.services.live.finalise import SessionEnd
from app.services.takedown import held_content
from app.services.takedown.takedown_refusal import FileUnderTakedownError


def _file(db_session, owner, *, quarantined: bool) -> MediaFile:
    file_uuid = str(uuid.uuid4())
    media_file = MediaFile(
        uuid=file_uuid,
        filename="held.wav",
        title="held",
        storage_path=f"media/test/{file_uuid}.wav",
        content_type="audio/wav",
        file_size=4096,
        status=FileStatus.QUARANTINED if quarantined else FileStatus.ERROR,
        pre_quarantine_status="error" if quarantined else None,
        is_quarantined=quarantined,
        user_id=owner.id,
    )
    db_session.add(media_file)
    db_session.flush()
    db_session.add(
        TranscriptSegment(media_file_id=media_file.id, start_time=0.0, end_time=1.0, text="kept")
    )
    db_session.commit()
    return media_file


def _segments(db_session, file_id: int) -> int:
    db_session.expire_all()
    return int(db_session.query(TranscriptSegment).filter_by(media_file_id=file_id).count())


# --- reset_file_for_retry ----------------------------------------------------------------------


@pytest.mark.parametrize("quarantined", [True, False])
def test_the_retry_reset_never_deletes_a_quarantined_transcript(
    quarantined, db_session, normal_user, monkeypatch
):
    from app.services.jobs import file_retry

    monkeypatch.setattr(file_retry, "transcript_is_regenerable", lambda db, f: True)
    media_file = _file(db_session, normal_user, quarantined=quarantined)

    reset = file_retry.reset_file_for_retry(db_session, int(media_file.id))

    assert reset is not quarantined
    assert _segments(db_session, int(media_file.id)) == (1 if quarantined else 0)


# --- the pre-dispatch gate ----------------------------------------------------------------------


def test_the_pre_dispatch_gate_refuses_a_quarantined_file_and_writes_nothing(
    db_session, normal_user
):
    from app.tasks.transcription.dispatch import _run_pre_dispatch_gate

    media_file = _file(db_session, normal_user, quarantined=True)

    with pytest.raises(FileUnderTakedownError):
        _run_pre_dispatch_gate(db_session, media_file, str(media_file.uuid), "run-1")

    db_session.expire_all()
    stored = db_session.get(MediaFile, media_file.id)
    assert stored is not None
    assert (stored.status, stored.pre_quarantine_status) == (FileStatus.QUARANTINED, "error")


def test_the_pre_dispatch_gate_lets_a_file_not_under_takedown_through(db_session, normal_user):
    from app.tasks.transcription.dispatch import _run_pre_dispatch_gate

    media_file = _file(db_session, normal_user, quarantined=False)

    _run_pre_dispatch_gate(db_session, media_file, str(media_file.uuid), "run-1")

    db_session.expire_all()
    stored = db_session.get(MediaFile, media_file.id)
    assert stored is not None
    assert stored.status == FileStatus.ERROR


# --- the processing gate's file form -----------------------------------------------------------


@pytest.mark.parametrize("quarantined", [True, False])
def test_the_file_processing_gate_refuses_only_a_quarantined_file(
    quarantined, db_session, normal_user
):
    from app.legal.processing_gate import require_processing_allowed_for_file

    media_file = _file(db_session, normal_user, quarantined=quarantined)

    if quarantined:
        with pytest.raises(FileUnderTakedownError):
            require_processing_allowed_for_file(db_session, media_file)
    else:
        require_processing_allowed_for_file(db_session, media_file)
        assert media_file.is_quarantined is False


# --- live backup recovery -----------------------------------------------------------------------


@pytest.mark.parametrize("quarantined", [True, False])
def test_the_live_backup_recovery_refuses_a_quarantined_file_before_storing(
    quarantined, db_session, normal_user, monkeypatch
):
    from app.services.live import recovery

    media_file = _file(db_session, normal_user, quarantined=quarantined)
    row = SimpleNamespace(media_file_id=media_file.id, state="ended", archive=None)
    monkeypatch.setattr(recovery.q, "get_owned_session", lambda db, user_id, session_uuid: row)
    monkeypatch.setattr(recovery, "_recoverable", lambda row, media: True)

    if quarantined:
        with pytest.raises(FileUnderTakedownError):
            recovery.prepare(db_session, int(normal_user.id), str(uuid.uuid4()), "b.webm")
    else:
        target = recovery.prepare(db_session, int(normal_user.id), str(uuid.uuid4()), "b.webm")
        assert target.file_id == media_file.id


# --- URL download -------------------------------------------------------------------------------


@pytest.mark.parametrize("quarantined", [True, False])
def test_a_url_download_stands_down_for_a_quarantined_placeholder(
    quarantined, db_session, normal_user
):
    from app.tasks.media_sources.youtube_processing import _gate_delivery

    media_file = _file(db_session, normal_user, quarantined=quarantined)
    request = SimpleNamespace(retries=0, id=None)

    stopped = _gate_delivery(db_session, media_file, request)

    assert (stopped is not None and stopped["status"] == "skipped") is quarantined


# --- an object stored after the takedown -------------------------------------------------------


def _ended(*, report: EngineReport | None, object_key: str) -> SessionEnd:
    return SessionEnd(
        reason="client_stop",
        duration_s=1.0,
        object_key=object_key,
        size_bytes=1,
        sha256="ab" * 32,
        archive_complete=True,
        tail=(),
        asr_provider="ot-engine/live",
        asr_model="parakeet",
        report=report,
    )


@pytest.fixture
def settled(monkeypatch) -> list[tuple[int, bool]]:
    """Record what storage was settled to, instead of writing object tags."""
    calls: list[tuple[int, bool]] = []

    def _settle(snapshot: Any, read_quarantined: Any) -> Any:
        calls.append((int(snapshot.id), read_quarantined()))
        return SimpleNamespace(complete=True)

    monkeypatch.setattr(held_content, "settle_file", _settle)
    return calls


def test_a_new_object_of_a_quarantined_file_is_tagged_and_left_pending_for_release(
    db_session, normal_user, settled
):
    media_file = _file(db_session, normal_user, quarantined=True)

    assert held_content.hold_stored_content(db_session, int(media_file.id)) is True

    assert settled == [(media_file.id, True)]
    db_session.expire_all()
    stored = db_session.get(MediaFile, media_file.id)
    assert stored is not None
    assert (stored.status, stored.pre_quarantine_status) == (FileStatus.QUARANTINED, "pending")


def test_a_new_object_of_a_file_not_under_takedown_is_left_to_its_writer(
    db_session, normal_user, settled
):
    media_file = _file(db_session, normal_user, quarantined=False)

    assert held_content.hold_stored_content(db_session, int(media_file.id)) is False

    assert settled == []


@pytest.mark.parametrize("quarantined", [True, False])
def test_a_legacy_engine_archive_starts_no_batch_pass_for_a_quarantined_file(
    quarantined, db_session, normal_user, settled
):
    from app.services.live import finalise

    media_file = _file(db_session, normal_user, quarantined=quarantined)
    ended = _ended(report=None, object_key="engine/archive.wav")

    held = finalise._held_back(db_session, int(media_file.id), ended)

    assert held is quarantined
    assert len(settled) == (1 if quarantined else 0)


def test_a_segmented_archive_is_left_to_its_assembly(db_session, normal_user, settled):
    from app.services.live import finalise

    media_file = _file(db_session, normal_user, quarantined=True)
    ended = _ended(report=EngineReport(480_000, 3, "ab" * 32, (), True), object_key="")

    assert finalise._held_back(db_session, int(media_file.id), ended) is False
    assert settled == []


# --- an upload whose row became unavailable while its bytes moved -----------------------------


@pytest.mark.parametrize("state", ["quarantined", "trashed", "available"])
def test_the_upload_dispatch_tail_holds_back_a_row_taken_down_or_trashed_mid_upload(
    state, db_session, normal_user, monkeypatch, settled
):
    """The direct upload and the presigned completion share this tail: a takedown or a trash
    that committed while the bytes moved leaves the row PENDING and starts nothing."""
    from datetime import UTC
    from datetime import datetime
    from datetime import timedelta

    from app.services.files import upload_dispatch

    dispatched: list[int] = []

    def _dispatch(db_file: MediaFile, **_kw: Any) -> str:
        dispatched.append(int(db_file.id))
        return "run"

    monkeypatch.setattr(upload_dispatch, "dispatch_upload_pipeline", _dispatch)
    media_file = _file(db_session, normal_user, quarantined=state == "quarantined")
    if state == "trashed":
        when = datetime.now(UTC) - timedelta(minutes=5)
        media_file.deleted_at, media_file.purge_after = when, when + timedelta(days=30)
        media_file.trash_origin = "user"
        db_session.commit()

    result = upload_dispatch.dispatch_upload_pipeline_or_mark_error(
        db_session, media_file, user_id=normal_user.id, whisper_model=None, task_id=None
    )

    expected: dict[str, tuple[str | None, list[int], list[tuple[int, bool]]]] = {
        "quarantined": (None, [], [(media_file.id, True)]),
        "trashed": (None, [], []),
    }
    assert (result, dispatched, settled) == expected.get(state, ("run", [media_file.id], []))
