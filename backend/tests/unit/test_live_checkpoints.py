"""Checkpoints of a live session against Postgres (issue #69): stored once per ``seq``, read in
``seq`` order whatever the arrival order, and the draft is built from them. Run with
``scripts/test/run-backend-tests.sh --throwaway-db``."""

from __future__ import annotations

import pytest
from sqlalchemy import func
from sqlalchemy import select

from app.models.live_session import LiveSession
from app.models.live_session import LiveSessionCheckpoint
from app.models.transcript_segment import TranscriptSegment
from app.services.live import checkpoint_queries as cq
from app.services.live import checkpoints
from app.services.live import finalise
from app.services.live import session_queries as q
from app.services.live.draft import DraftSegment
from app.services.live.draft import build_draft
from app.tasks.live.live_handoff import PORTS

pytestmark = pytest.mark.unit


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
    db_session.commit()
    return row


def _cp(seq: int, *segments: DraftSegment, archive=None) -> checkpoints.Checkpoint:
    return checkpoints.Checkpoint(
        seq=seq, duration_s=30.0 * seq, segments=tuple(segments), archive=archive
    )


def _count(db, session_row) -> int:
    return int(
        db.execute(
            select(func.count()).where(LiveSessionCheckpoint.live_session_id == session_row.id)
        ).scalar_one()
    )


def test_a_repeated_seq_is_stored_once_and_the_first_copy_stands(db_session, session_row) -> None:
    first = checkpoints.record_checkpoint(
        db_session, str(session_row.uuid), _cp(1, DraftSegment("kept", 0.0, 1.0))
    )
    again = checkpoints.record_checkpoint(
        db_session, str(session_row.uuid), _cp(1, DraftSegment("ignored", 0.0, 1.0))
    )
    assert (first, again) == (True, False)
    assert _count(db_session, session_row) == 1
    texts = [s.text for s in checkpoints.stored_segments(db_session, session_row.id)]
    assert texts == ["kept"]


def test_checkpoints_arriving_out_of_order_build_the_same_draft(db_session, session_row) -> None:
    parts = [
        _cp(1, DraftSegment("one", 0.0, 1.0, speaker=0)),
        _cp(2, DraftSegment("two", 31.0, 32.0, speaker=1)),
        _cp(3, DraftSegment("three", 61.0, 62.0, speaker=0)),
    ]
    for cp in (parts[2], parts[0], parts[1]):
        checkpoints.record_checkpoint(db_session, str(session_row.uuid), cp)
    stored = build_draft(checkpoints.stored_segments(db_session, session_row.id), language="en")
    in_order = build_draft([s for cp in parts for s in cp.segments], language="en")
    assert stored == in_order


def test_the_pages_of_checkpoints_cover_every_row(db_session, session_row, monkeypatch) -> None:
    monkeypatch.setattr(cq, "PAGE_SIZE", 2)
    for seq in range(1, 6):
        checkpoints.record_checkpoint(
            db_session, str(session_row.uuid), _cp(seq, DraftSegment(f"s{seq}", seq, seq + 0.5))
        )
    texts = [s.text for s in checkpoints.stored_segments(db_session, session_row.id)]
    assert texts == ["s1", "s2", "s3", "s4", "s5"]


def test_a_checkpoint_opens_a_minted_session_and_keeps_the_archive(db_session, session_row) -> None:
    archive = {"object_key": "live/f/audio.wav", "upload_id": "u", "parts": []}
    checkpoints.record_checkpoint(db_session, str(session_row.uuid), _cp(2, archive=archive))
    checkpoints.record_checkpoint(db_session, str(session_row.uuid), _cp(1))
    db_session.refresh(session_row)
    assert session_row.state == "open" and session_row.opened_at is not None
    assert session_row.checkpoint_seq == 2
    assert session_row.archive == archive


def test_a_checkpoint_of_a_session_that_is_over_is_not_stored(db_session, session_row) -> None:
    session_row.state = "abandoned"
    db_session.commit()
    stored = checkpoints.record_checkpoint(db_session, str(session_row.uuid), _cp(1))
    assert stored is False
    assert _count(db_session, session_row) == 0


def test_the_draft_of_a_finished_session_is_its_checkpoints_then_its_tail(
    db_session, session_row
) -> None:
    checkpoints.record_checkpoint(
        db_session, str(session_row.uuid), _cp(1, DraftSegment("early", 0.0, 1.0, speaker=0))
    )
    session_row.state = "ending"
    db_session.commit()
    ended = finalise.SessionEnd(
        reason="client_stop",
        duration_s=40.0,
        object_key="live/f/audio.wav",
        size_bytes=10,
        sha256="ab" * 32,
        archive_complete=True,
        tail=(DraftSegment("late", 31.0, 32.0, speaker=0),),
        asr_provider="ot-engine/live",
        asr_model="parakeet",
    )
    finalise.finalise_session(
        db_session,
        session_row,
        ended,
        finalise.Ports(PORTS.save_draft, lambda _uuid: "task", lambda _uuid: "task"),
    )
    texts = db_session.scalars(
        select(TranscriptSegment.text)
        .where(TranscriptSegment.media_file_id == session_row.media_file_id)
        .order_by(TranscriptSegment.start_time)
    ).all()
    assert list(texts) == ["early", "late"]
    assert _count(db_session, session_row) == 0


def test_the_erasure_receipt_counts_the_checkpoints_of_an_erased_file(
    db_session, session_row
) -> None:
    from app.services.erasure_receipt.inventory import STORES
    from app.services.erasure_receipt.types import Captured
    from app.services.erasure_receipt.types import ErasureScope

    checkpoints.record_checkpoint(
        db_session, str(session_row.uuid), _cp(1, DraftSegment("private words", 0.0, 1.0))
    )
    store = next(s for s in STORES if s.key == "pg.live_session_checkpoint")
    scope = ErasureScope("file", file_ids=(int(session_row.media_file_id),))
    mine = Captured(file_ids=[int(session_row.media_file_id)])

    assert store.count(scope, mine, db_session) == 1
    assert store.count(scope, Captured(file_ids=[0]), db_session) == 0
