"""The live-session sweeper against Postgres (issue #69). Run with
``scripts/test/run-backend-tests.sh --throwaway-db``.

The object store and the file destroy are recorders (their own suites cover them); the rows, the
claims, the draft and the hand-off are real.
"""

from __future__ import annotations

import contextlib
import inspect
import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import delete
from sqlalchemy import select
from sqlalchemy import text
from sqlalchemy import update

from app.models.live_session import LiveSession
from app.models.media import MediaFile
from app.models.transcript_segment import TranscriptSegment
from app.services.live import archive_recovery
from app.services.live import checkpoints
from app.services.live import finalise
from app.services.live import session_queries as q
from app.services.live import sweeper
from app.services.live import sweeper_queries as sq
from app.services.live.archive_keys import archive_key
from app.services.live.archive_keys import wav_archive_key
from app.services.live.draft import DraftSegment
from app.tasks.live.live_handoff import PORTS

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
ABANDON_AFTER_S = 120


class _Handoff:
    """The real draft writer, and a dispatcher that only records."""

    def __init__(self) -> None:
        self.dispatched: list[str] = []
        self.assembled: list[str] = []

    def ports(self) -> finalise.Ports:
        def dispatch(file_uuid: str) -> str:
            self.dispatched.append(file_uuid)
            return "task"

        def assemble(session_uuid: str) -> str:
            self.assembled.append(session_uuid)
            return "task"

        return finalise.Ports(save_draft=PORTS.save_draft, dispatch=dispatch, assemble=assemble)


@pytest.fixture
def handoff() -> _Handoff:
    return _Handoff()


@pytest.fixture
def factory(db_session):
    @contextlib.contextmanager
    def one_session():
        yield db_session
        db_session.commit()

    return one_session


class _Discarder:
    """Removes the file row (the session goes by ``ON DELETE CASCADE``) and records it."""

    def __init__(self) -> None:
        self.removed: list[int] = []

    def __call__(self, db, file_id: int) -> bool:
        db.execute(delete(MediaFile).where(MediaFile.id == file_id))
        self.removed.append(file_id)
        return True


@pytest.fixture
def discarded() -> _Discarder:
    return _Discarder()


@pytest.fixture
def recovered(monkeypatch):
    """What the object store holds for the archive key, whatever the key is."""
    holder = {"archive": archive_recovery.RecoveredArchive("live/x/audio.wav", 4096)}
    monkeypatch.setattr(
        sweeper.archive_recovery, "complete_or_abort", lambda key: holder["archive"]
    )
    monkeypatch.setattr(sweeper.archive_assembly, "has_segments", lambda file_uuid: False)
    return holder


def _make(db, user, state: str, silent_for_s: int) -> LiveSession:
    media = q.create_live_file(db, user_id=user.id, organization_id=None, title="t")
    row = q.create_session(
        db,
        media_file_id=media.id,
        user_id=user.id,
        organization_id=None,
        engine_id="e",
        language="en",
        engine_requested="auto",
        engine_resolved="parakeet",
    )
    db.execute(
        update(LiveSession)
        .where(LiveSession.id == row.id)
        .values(state=state, last_heartbeat_at=NOW - timedelta(seconds=silent_for_s))
    )
    db.commit()
    db.refresh(row)
    return row


def _sweep(factory, handoff, discarded, **kw):
    return sweeper.sweep(
        factory, handoff.ports(), discarded, now=NOW, abandon_after_s=ABANDON_AFTER_S, **kw
    )


def _checkpoint(db, row, seq: int, *segments: DraftSegment, silent_for_s: int = 600) -> None:
    """Store a checkpoint, then put the heartbeat back (a checkpoint counts as a sign of life)."""
    checkpoints.record_checkpoint(
        db,
        str(row.uuid),
        checkpoints.Checkpoint(seq=seq, duration_s=30.0 * seq, segments=segments, archive=None),
    )
    db.execute(
        update(LiveSession)
        .where(LiveSession.id == row.id)
        .values(last_heartbeat_at=NOW - timedelta(seconds=silent_for_s))
    )
    db.commit()


def test_an_open_session_with_no_heartbeat_is_finalised_from_its_checkpoints(
    db_session, normal_user, factory, handoff, discarded, recovered
) -> None:
    row = _make(db_session, normal_user, "open", silent_for_s=600)
    _checkpoint(db_session, row, 1, DraftSegment("hello", 0.0, 1.0, speaker=0))
    _checkpoint(db_session, row, 2, DraftSegment("again", 31.0, 32.0, speaker=1))

    report = _sweep(factory, handoff, discarded)

    assert (report.abandoned, report.discarded, report.failed) == (1, 0, 0)
    db_session.refresh(row)
    assert row.state == "abandoned" and row.end_reason == "abandoned"
    texts = db_session.scalars(
        select(TranscriptSegment.text)
        .where(TranscriptSegment.media_file_id == row.media_file_id)
        .order_by(TranscriptSegment.start_time)
    ).all()
    assert list(texts) == ["hello", "again"]
    media = db_session.get(MediaFile, row.media_file_id)
    assert (media.storage_path, media.file_size, media.duration) == ("live/x/audio.wav", 4096, 60.0)
    assert handoff.dispatched == [str(media.uuid)]
    left = db_session.execute(
        text("SELECT count(*) FROM live_session_checkpoint WHERE live_session_id = :i"),
        {"i": row.id},
    ).scalar_one()
    assert left == 0


def test_a_second_sweep_does_not_end_the_session_again(
    db_session, normal_user, factory, handoff, discarded, recovered
) -> None:
    row = _make(db_session, normal_user, "open", silent_for_s=600)
    _checkpoint(db_session, row, 1, DraftSegment("x", 0.0, 1.0))
    _sweep(factory, handoff, discarded)
    again = _sweep(factory, handoff, discarded)
    assert (again.abandoned, again.discarded) == (0, 0)
    assert len(handoff.dispatched) == 1


def test_a_session_with_a_fresh_heartbeat_is_untouched(
    db_session, normal_user, factory, handoff, discarded, recovered
) -> None:
    row = _make(db_session, normal_user, "open", silent_for_s=ABANDON_AFTER_S - 20)
    report = _sweep(factory, handoff, discarded)
    assert (report.abandoned, report.discarded, report.failed) == (0, 0, 0)
    db_session.refresh(row)
    assert row.state == "open"
    assert handoff.dispatched == []


def test_a_minted_session_older_than_five_minutes_is_closed_and_its_empty_file_removed(
    db_session, normal_user, factory, handoff, discarded, recovered
) -> None:
    stale = _make(db_session, normal_user, "minted", silent_for_s=sweeper.MINTED_EXPIRE_S + 60)
    fresh = _make(db_session, normal_user, "minted", silent_for_s=sweeper.MINTED_EXPIRE_S - 60)
    stale_file, fresh_id = stale.media_file_id, fresh.id

    report = _sweep(factory, handoff, discarded)

    assert report.discarded == 1
    assert discarded.removed == [stale_file]
    assert db_session.scalars(select(LiveSession.id).where(LiveSession.id == fresh_id)).all() == [
        fresh_id
    ]
    assert q.count_unfinished_sessions(db_session, normal_user.id) == 1


def test_a_session_the_engine_refused_before_it_opened_is_discarded_without_waiting(
    db_session, normal_user, factory, discarded
) -> None:
    """Just minted, so far from the five-minute sweep, yet the engine has said it never opened."""
    row = _make(db_session, normal_user, "minted", silent_for_s=1)
    file_id = row.media_file_id

    assert sweeper.discard_unopened(factory, discarded, row.uuid) is True

    assert discarded.removed == [file_id]
    assert q.count_unfinished_sessions(db_session, normal_user.id) == 0


def test_a_session_that_opened_is_not_discarded_as_unopened(
    db_session, normal_user, factory, discarded
) -> None:
    row = _make(db_session, normal_user, "open", silent_for_s=1)

    assert sweeper.discard_unopened(factory, discarded, row.uuid) is False

    assert discarded.removed == []


def test_an_unopened_session_whose_file_cannot_be_removed_gives_the_claim_back(
    db_session, normal_user, factory
) -> None:
    row = _make(db_session, normal_user, "minted", silent_for_s=1)

    with pytest.raises(RuntimeError):
        sweeper.discard_unopened(factory, lambda db, file_id: False, row.uuid)

    db_session.refresh(row)
    assert row.state == "minted"


def test_an_open_session_that_recorded_nothing_is_removed_with_its_file(
    db_session, normal_user, factory, handoff, discarded, recovered
) -> None:
    recovered["archive"] = archive_recovery.NO_ARCHIVE
    row = _make(db_session, normal_user, "open", silent_for_s=600)
    file_id = row.media_file_id

    report = _sweep(factory, handoff, discarded)

    assert (report.discarded, report.abandoned) == (1, 0)
    assert discarded.removed == [file_id]
    assert handoff.dispatched == []


def test_a_session_with_text_but_no_audio_keeps_its_draft_and_starts_no_batch_pass(
    db_session, normal_user, factory, handoff, discarded, recovered
) -> None:
    recovered["archive"] = archive_recovery.NO_ARCHIVE
    row = _make(db_session, normal_user, "ending", silent_for_s=600)
    _checkpoint(db_session, row, 1, DraftSegment("kept", 0.0, 1.0))

    report = _sweep(factory, handoff, discarded)

    assert report.abandoned == 1
    db_session.refresh(row)
    assert row.state == "abandoned"
    assert handoff.dispatched == []
    assert discarded.removed == []


def test_a_file_that_cannot_be_removed_releases_the_claim_and_is_retried(
    db_session, normal_user, factory, handoff, recovered
) -> None:
    row = _make(db_session, normal_user, "minted", silent_for_s=sweeper.MINTED_EXPIRE_S + 60)
    report = _sweep(factory, handoff, lambda db, file_id: False)
    assert (report.discarded, report.failed) == (0, 1)
    db_session.refresh(row)
    assert row.state == "minted"


def test_one_failing_session_does_not_stop_the_others(
    db_session, normal_user, factory, handoff, discarded, recovered, monkeypatch
) -> None:
    first = _make(db_session, normal_user, "open", silent_for_s=900)
    second = _make(db_session, normal_user, "open", silent_for_s=800)
    _checkpoint(db_session, first, 1, DraftSegment("a", 0.0, 1.0), silent_for_s=900)
    _checkpoint(db_session, second, 1, DraftSegment("b", 0.0, 1.0), silent_for_s=800)
    calls: list[str] = []

    def flaky(key: str) -> archive_recovery.RecoveredArchive:
        calls.append(key)
        if len(calls) == 1:
            raise OSError("object store down")
        return archive_recovery.RecoveredArchive(key, 1)

    monkeypatch.setattr(sweeper.archive_recovery, "complete_or_abort", flaky)

    report = _sweep(factory, handoff, discarded)

    assert (report.failed, report.abandoned) == (1, 1)
    db_session.refresh(first)
    db_session.refresh(second)
    assert (first.state, second.state) == ("open", "abandoned")


def test_a_sweep_handles_at_most_the_batch_per_kind(
    db_session, normal_user, factory, handoff, discarded, recovered
) -> None:
    for _ in range(3):
        _make(db_session, normal_user, "minted", silent_for_s=sweeper.MINTED_EXPIRE_S + 60)
    report = _sweep(factory, handoff, discarded, batch=2)
    assert report.discarded == 2


def test_the_page_read_has_no_offset_and_follows_the_cursor(db_session, normal_user) -> None:
    rows = [_make(db_session, normal_user, "open", silent_for_s=600 - i) for i in range(5)]
    cutoff = NOW - timedelta(seconds=ABANDON_AFTER_S)

    first = sq.stale_page(db_session, "open", cutoff, None, 2)
    second = sq.stale_page(
        db_session, "open", cutoff, (first[-1].last_heartbeat_at, first[-1].id), 2
    )

    assert [s.id for s in first + second] == [r.id for r in rows[:4]]
    assert ".offset(" not in inspect.getsource(sq)


def test_an_archive_is_kept_only_for_a_live_session_or_as_the_file_recording(
    db_session, normal_user
) -> None:
    """``kept_archive_file_uuids``: what the ``live/`` orphan sweep must not remove."""
    running = _make(db_session, normal_user, "open", 0)
    recorded = _make(db_session, normal_user, "ended", 0)
    revoked = _make(db_session, normal_user, "ended", 0)
    files = {
        row.id: db_session.get(MediaFile, row.media_file_id) for row in (running, recorded, revoked)
    }
    recorded_file = files[recorded.id]
    recorded_file.storage_path = archive_key(str(recorded_file.uuid))
    _end(revoked, db_session, "ended", reason="revoked")
    db_session.commit()
    erased = uuid_pkg.uuid4()
    asked = [f.uuid for f in files.values()] + [erased]

    kept = sq.kept_archive_file_uuids(db_session, asked)

    assert kept == {files[running.id].uuid, recorded_file.uuid}
    assert sq.any_media_file(db_session)


def test_an_abandoned_session_with_parts_is_finalised_and_queues_the_assembly(
    db_session, normal_user, factory, handoff, discarded, monkeypatch
) -> None:
    """Red against the old sweeper: it asked for the multipart upload of ``live/.../audio.wav``,
    found nothing and discarded the file although the engine's segments were in the bucket."""
    monkeypatch.setattr(sweeper.archive_assembly, "has_segments", lambda file_uuid: True)
    monkeypatch.setattr(
        sweeper.archive_recovery,
        "complete_or_abort",
        lambda key: pytest.fail("a session with parts has no multipart upload to complete"),
    )
    row = _make(db_session, normal_user, "open", silent_for_s=600)

    report = _sweep(factory, handoff, discarded)

    assert (report.abandoned, report.discarded, report.failed) == (1, 0, 0)
    assert handoff.assembled == [str(row.uuid)] and handoff.dispatched == []
    db_session.refresh(row)
    assert row.state == "abandoned"
    assert row.archive is not None
    assert row.archive["layout"] == "segments" and row.archive["total_samples"] is None
    assert discarded.removed == []


def test_a_checkpointed_parts_prefix_is_never_used_as_the_legacy_key() -> None:
    file_uuid = "0b2c9f64-8a5d-4f0e-9a41-6f1b2f3c4d5e"
    assert sweeper._legacy_key("live-parts/x/", file_uuid) == wav_archive_key(file_uuid)
    assert sweeper._legacy_key("live/y/audio.wav", file_uuid) == "live/y/audio.wav"
    assert sweeper._legacy_key(None, file_uuid) == wav_archive_key(file_uuid)


def _end(
    row: LiveSession,
    db: Session,
    state: str,
    *,
    reason: str = "client_stop",
    storage_path: str = "",
) -> MediaFile:
    media = db.get(MediaFile, row.media_file_id)
    assert media is not None
    media.storage_path = storage_path
    db.execute(
        update(LiveSession).where(LiveSession.id == row.id).values(state=state, end_reason=reason)
    )
    db.commit()
    return media


def test_parts_are_kept_while_an_assembly_is_pending_and_removed_once_it_is_attached(
    db_session, normal_user
) -> None:
    running = _make(db_session, normal_user, "open", 0)
    pending = _make(db_session, normal_user, "ended", 0)
    attached = _make(db_session, normal_user, "ended", 0)
    revoked = _make(db_session, normal_user, "ended", 0)
    files = {
        "running": db_session.get(MediaFile, running.media_file_id),
        "pending": _end(pending, db_session, "ended"),
        "attached": _end(attached, db_session, "ended"),
        "revoked": _end(revoked, db_session, "ended", reason="revoked"),
    }
    files["attached"].storage_path = archive_key(str(files["attached"].uuid))
    db_session.commit()
    asked = [f.uuid for f in files.values()] + [uuid_pkg.uuid4()]

    parts = sq.kept_parts_file_uuids(db_session, asked)
    assembled = sq.kept_archive_file_uuids(db_session, asked)

    assert parts == {files["running"].uuid, files["pending"].uuid}
    # The attached recording keeps ``live/``; the object of a pending assembly may exist before
    # it is attached, so it is kept too.
    assert assembled == {files["running"].uuid, files["pending"].uuid, files["attached"].uuid}


def test_only_a_finished_unrevoked_unheld_session_with_no_recording_is_owed_an_assembly(
    db_session, normal_user
) -> None:
    """Pending wave run (needs Postgres): the re-dispatch sweep's one query."""
    from app.services.live import assembly_queries as aq

    names = ("pending", "abandoned", "attached", "revoked", "held")
    rows = {n: _make(db_session, normal_user, "ended", 0) for n in names}
    running = _make(db_session, normal_user, "open", 0)
    files = {n: _end(rows[n], db_session, "ended") for n in names}
    files["abandoned"] = _end(rows["abandoned"], db_session, "abandoned", reason="abandoned")
    files["revoked"] = _end(rows["revoked"], db_session, "ended", reason="revoked")
    files["attached"].storage_path = archive_key(str(files["attached"].uuid))
    files["held"].legal_hold = True
    db_session.commit()
    asked = [f.uuid for f in files.values()] + [
        db_session.get(MediaFile, running.media_file_id).uuid,
        uuid_pkg.uuid4(),
    ]

    owed = aq.pending_assemblies(db_session, asked)

    assert {p.session_id for p in owed} == {rows["pending"].id, rows["abandoned"].id}
    assert aq.pending_assemblies(db_session, []) == []


def test_a_refused_assembly_leaves_the_file_in_error_with_the_fixed_sentence(
    db_session, normal_user
) -> None:
    """Pending wave run (needs Postgres): ``assembly_queries.mark_file_failed``."""
    from app.core.enums import FileStatus
    from app.services.live import assembly_queries as aq
    from app.services.transcription.error_categorization_service import (
        LIVE_RECORDING_FAILED_MESSAGE,
    )

    row = _make(db_session, normal_user, "ended", 0)
    media = db_session.get(MediaFile, row.media_file_id)
    assert media.status == FileStatus.PROCESSING

    aq.mark_file_failed(db_session, int(media.id), LIVE_RECORDING_FAILED_MESSAGE, "invalid_media")
    db_session.commit()
    db_session.refresh(media)

    assert media.status == FileStatus.ERROR
    assert media.last_error_message == LIVE_RECORDING_FAILED_MESSAGE
    assert media.error_category == "invalid_media"
    assert media.completed_at is not None


def test_a_quarantined_files_session_is_not_owed_an_assembly_until_its_release(
    db_session, normal_user
) -> None:
    """D-046 (needs Postgres): the re-dispatch sweep leaves a file under takedown alone."""
    from app.services.live import assembly_queries as aq

    held_row, free_row = (_make(db_session, normal_user, "ended", 0) for _ in range(2))
    held, free = _end(held_row, db_session, "ended"), _end(free_row, db_session, "ended")
    held.is_quarantined = True
    db_session.commit()

    owed = aq.pending_assemblies(db_session, [held.uuid, free.uuid])

    assert {p.session_id for p in owed} == {free_row.id}
    held.is_quarantined = False
    db_session.commit()
    assert {p.session_id for p in aq.pending_assemblies(db_session, [held.uuid])} == {held_row.id}
