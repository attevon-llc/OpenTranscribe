"""``finalise_session``: one end per session, the draft through the real transcript writers,
no row carries a profile (issue #69). Real Postgres (``scripts/test/run-backend-tests.sh
--throwaway-db``)."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.models.live_session import LiveSession
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.transcript_segment import TranscriptSegment
from app.services.live import archive_assembly as aa
from app.services.live import finalise
from app.services.live import session_queries as q
from app.services.live.draft import DraftSegment
from app.tasks.live.live_handoff import PORTS

pytestmark = pytest.mark.unit

KEY = "live/f/audio.wav"


@pytest.fixture
def session_row(db_session, normal_user) -> LiveSession:
    media = q.create_live_file(db_session, user_id=normal_user.id, organization_id=None, title="t")
    row = q.create_session(
        db_session,
        media_file_id=media.id,
        user_id=normal_user.id,
        organization_id=None,
        engine_id="e",
        language="en",
        engine_requested="auto",
        engine_resolved="parakeet",
    )
    row.state = "ending"
    db_session.commit()
    return row


def _ended(key: str = KEY) -> finalise.SessionEnd:
    return finalise.SessionEnd(
        reason="client_stop",
        duration_s=7.5,
        object_key=key,
        size_bytes=240_044,
        sha256="ab" * 32,
        archive_complete=bool(key),
        tail=(
            DraftSegment("hello there", 0.0, 1.5, speaker=1),
            DraftSegment("hi", 1.6, 2.0, speaker=0),
        ),
        asr_provider="ot-engine/live",
        asr_model="parakeet",
    )


class _Recorder:
    def __init__(self, fail_dispatch: int = 0) -> None:
        self.saved = 0
        self.dispatched: list[str] = []
        self.assembled: list[str] = []
        self.fail_dispatch = fail_dispatch

    def ports(self) -> finalise.Ports:
        def save(db, session, draft, ended) -> None:
            self.saved += 1
            PORTS.save_draft(db, session, draft, ended)

        def dispatch(file_uuid: str) -> str:
            if self.fail_dispatch:
                self.fail_dispatch -= 1
                raise RuntimeError("broker down")
            self.dispatched.append(file_uuid)
            return "task"

        def assemble(session_uuid: str) -> str:
            self.assembled.append(session_uuid)
            return "task"

        return finalise.Ports(save_draft=save, dispatch=dispatch, assemble=assemble)


def test_session_ended_twice_finalises_once(db_session, session_row) -> None:
    rec = _Recorder()
    first = finalise.finalise_session(db_session, session_row, _ended(), rec.ports())
    second = finalise.finalise_session(db_session, session_row, _ended(), rec.ports())
    assert (first, second) == (True, False)
    assert rec.saved == 1
    assert len(rec.dispatched) == 1
    db_session.refresh(session_row)
    assert session_row.state == "ended" and session_row.end_reason == "client_stop"


def test_the_draft_has_generic_speakers_and_no_profile(db_session, session_row) -> None:
    finalise.finalise_session(db_session, session_row, _ended(), _Recorder().ports())
    speakers = db_session.scalars(
        select(Speaker).where(Speaker.media_file_id == session_row.media_file_id)
    ).all()
    assert sorted(s.name for s in speakers) == ["SPEAKER_00", "SPEAKER_01"]
    assert all(s.profile_id is None and not s.verified for s in speakers)
    texts = db_session.scalars(
        select(TranscriptSegment.text)
        .where(TranscriptSegment.media_file_id == session_row.media_file_id)
        .order_by(TranscriptSegment.start_time)
    ).all()
    assert list(texts) == ["hello there", "hi"]


def test_the_file_points_at_the_archive(db_session, session_row) -> None:
    finalise.finalise_session(db_session, session_row, _ended(), _Recorder().ports())
    db_session.refresh(session_row)
    assert session_row.archive == {"object_key": KEY, "bytes": 240_044, "sha256": "ab" * 32}
    media = db_session.get(MediaFile, session_row.media_file_id)
    assert (media.storage_path, media.file_size, media.duration) == (KEY, 240_044, 7.5)


def test_a_failed_hand_off_is_retried_by_the_next_session_ended(db_session, session_row) -> None:
    rec = _Recorder(fail_dispatch=1)
    with pytest.raises(RuntimeError):
        finalise.finalise_session(db_session, session_row, _ended(), rec.ports())
    db_session.refresh(session_row)
    assert session_row.state == "ending"
    assert finalise.finalise_session(db_session, session_row, _ended(), rec.ports()) is True
    assert len(rec.dispatched) == 1
    segments = db_session.scalars(
        select(TranscriptSegment).where(
            TranscriptSegment.media_file_id == session_row.media_file_id
        )
    ).all()
    assert len(segments) == 2


def test_a_legacy_archive_of_a_quarantined_file_is_tagged_and_starts_no_batch_pass(
    db_session, session_row, monkeypatch
) -> None:
    """D-046: the engine wrote the object after the takedown tagged the file's objects, so it is
    settled against the takedown, the session still ends with its draft, and the batch pass waits
    for the release (the file records PENDING behind QUARANTINED)."""
    from app.core.enums import FileStatus
    from app.services.takedown import held_content

    settled: list[str | None] = []

    def _settle(snapshot: held_content.MediaSnapshot, read: object) -> SimpleNamespace:
        settled.append(snapshot.storage_path)
        return SimpleNamespace(complete=True)

    monkeypatch.setattr(held_content, "settle_file", _settle)
    media = db_session.get(MediaFile, session_row.media_file_id)
    media.is_quarantined = True
    media.pre_quarantine_status = FileStatus(media.status).value
    media.status = FileStatus.QUARANTINED
    db_session.commit()
    rec = _Recorder()

    assert finalise.finalise_session(db_session, session_row, _ended(), rec.ports()) is True

    assert (rec.saved, rec.dispatched, settled) == (1, [], [KEY])
    db_session.refresh(media)
    assert (media.status, media.pre_quarantine_status) == (FileStatus.QUARANTINED, "pending")
    db_session.refresh(session_row)
    assert session_row.state == "ended"


def test_no_archive_means_a_draft_and_no_batch_pass(db_session, session_row) -> None:
    rec = _Recorder()
    assert finalise.finalise_session(db_session, session_row, _ended(""), rec.ports()) is True
    assert rec.dispatched == []


def test_a_session_already_over_is_left_alone(db_session, session_row) -> None:
    session_row.state = "recovered"
    db_session.commit()
    rec = _Recorder()
    assert finalise.finalise_session(db_session, session_row, _ended(), rec.ports()) is False
    assert rec.saved == 0


def _segmented(report: aa.EngineReport | None = None) -> finalise.SessionEnd:
    return replace(
        _ended(""),
        archive_complete=True,
        report=report or aa.EngineReport(480_000, 3, "ab" * 32, (), True),
    )


def test_a_segmented_archive_queues_the_assembly_and_not_the_batch_pass(
    db_session, session_row
) -> None:
    rec = _Recorder()
    assert finalise.finalise_session(db_session, session_row, _segmented(), rec.ports())
    assert rec.assembled == [str(session_row.uuid)]
    assert rec.dispatched == []
    db_session.refresh(session_row)
    assert session_row.archive == aa.EngineReport(480_000, 3, "ab" * 32, (), True).as_json()
    media = db_session.get(MediaFile, session_row.media_file_id)
    assert (media.storage_path, media.duration) == ("", 7.5)  # the assembly writes the path


def test_a_segmented_session_ended_twice_queues_one_assembly(db_session, session_row) -> None:
    rec = _Recorder()
    finalise.finalise_session(db_session, session_row, _segmented(), rec.ports())
    assert not finalise.finalise_session(db_session, session_row, _segmented(), rec.ports())
    assert len(rec.assembled) == 1


def test_a_segmented_archive_with_no_segments_starts_nothing(db_session, session_row) -> None:
    rec = _Recorder()
    empty = _segmented(aa.EngineReport(0, 0, "", (), True))
    finalise.finalise_session(db_session, session_row, empty, rec.ports())
    assert rec.assembled == [] and rec.dispatched == []


def test_a_failed_assembly_queue_is_retried_by_the_next_session_ended(
    db_session, session_row
) -> None:
    rec = _Recorder()
    ports = rec.ports()

    def broken(_uuid: str) -> str:
        raise RuntimeError("broker down")

    with pytest.raises(RuntimeError):
        finalise.finalise_session(
            db_session, session_row, _segmented(), replace(ports, assemble=broken)
        )
    db_session.refresh(session_row)
    assert session_row.state == "ending"
    assert finalise.finalise_session(db_session, session_row, _segmented(), ports) is True
    assert rec.assembled == [str(session_row.uuid)]


def test_a_legacy_archive_of_a_trashed_file_waits_for_the_restore(
    db_session, session_row, monkeypatch
) -> None:
    """Owner ruling 2026-12-21: recovery skips a trashed file, so its batch pass is not started;
    the file records PENDING and the restore starts it. The trash keeps objects as they are."""
    from datetime import UTC
    from datetime import datetime
    from datetime import timedelta

    from app.core.enums import FileStatus
    from app.services.takedown import held_content

    settled: list[object] = []

    def _settle(snapshot: object, read: object) -> SimpleNamespace:
        settled.append(snapshot)
        return SimpleNamespace(complete=True)

    monkeypatch.setattr(held_content, "settle_file", _settle)
    media = db_session.get(MediaFile, session_row.media_file_id)
    when = datetime.now(UTC) - timedelta(minutes=5)
    media.deleted_at, media.purge_after, media.trash_origin = (
        when,
        when + timedelta(days=30),
        "user",
    )
    db_session.commit()
    rec = _Recorder()

    assert finalise.finalise_session(db_session, session_row, _ended(), rec.ports()) is True

    assert (rec.saved, rec.dispatched, settled) == (1, [], [])
    db_session.refresh(media)
    assert media.status == FileStatus.PENDING
