"""What a person confirmed on a live draft survives the batch result, by audio (issue #69).

Real Postgres (``scripts/test/run-backend-tests.sh --throwaway-db``). The draft is made by the real
``finalise_session`` and the batch result is saved by the real ``save_transcript_segments``, so the
rows the carry reads and writes are the ones the pipeline produces.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models.live_session import LiveSession
from app.models.speaker import Speaker
from app.services.live import finalise
from app.services.live import session_queries as q
from app.services.live.draft import DraftSegment
from app.tasks.live.live_handoff import PORTS
from app.tasks.transcription.speaker_processor import create_speaker_mapping
from app.tasks.transcription.speaker_processor import extract_unique_speakers
from app.tasks.transcription.speaker_processor import process_segments_with_speakers
from app.tasks.transcription.storage import save_transcript_segments
from app.utils.speaker_identity_detail import ORIGIN_TYPED
from app.utils.speaker_identity_source import record_human_identity

pytestmark = pytest.mark.unit


@pytest.fixture
def draft(db_session, normal_user):
    """A finished live session: speaker 0 talks at 0-10 and 20-30, speaker 1 at 10-20."""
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
    ended = finalise.SessionEnd(
        reason="client_stop",
        duration_s=30.0,
        object_key="live/f/audio.wav",
        size_bytes=1,
        sha256="",
        archive_complete=True,
        tail=(
            DraftSegment("one", 0.0, 10.0, speaker=0),
            DraftSegment("two", 10.0, 20.0, speaker=1),
            DraftSegment("three", 20.0, 30.0, speaker=0),
        ),
        asr_provider="ot-engine/live",
        asr_model="parakeet",
    )
    finalise.finalise_session(
        db_session,
        row,
        ended,
        finalise.Ports(PORTS.save_draft, lambda _uuid: "task", lambda _uuid: "task"),
    )
    return row


def _speaker(db, row: LiveSession, label: str) -> Speaker:
    found: Speaker | None = db.scalars(
        select(Speaker).where(Speaker.media_file_id == row.media_file_id, Speaker.name == label)
    ).first()
    assert found is not None, label
    db.refresh(found)
    return found


def _confirm(db, speaker: Speaker, name: str, user_id: int) -> None:
    """What ``PUT /speakers/{uuid}`` does for a typed name."""
    speaker.display_name = name
    speaker.verified = True
    record_human_identity(speaker, user_id=user_id, origin=ORIGIN_TYPED)
    db.commit()


def _batch_save(db, row: LiveSession, segments: list[tuple[str, float, float, str]]) -> None:
    raw = [
        {"text": t, "start": s, "end": e, "speaker": label, "words": []}
        for t, s, e, label in segments
    ]
    mapping = create_speaker_mapping(
        db, int(row.user_id), int(row.media_file_id), extract_unique_speakers(raw)
    )
    save_transcript_segments(
        db, int(row.media_file_id), process_segments_with_speakers(raw, mapping)
    )


def test_a_confirmed_name_follows_the_voice_when_the_batch_numbers_it_differently(
    db_session, draft, normal_user
) -> None:
    _confirm(db_session, _speaker(db_session, draft, "SPEAKER_00"), "Alice", normal_user.id)

    # The batch diarizer calls Alice's voice SPEAKER_01 and the other voice SPEAKER_00.
    _batch_save(
        db_session,
        draft,
        [
            ("a", 0.0, 10.0, "SPEAKER_01"),
            ("b", 10.0, 20.0, "SPEAKER_00"),
            ("c", 20.0, 30.0, "SPEAKER_01"),
            ("d", 40.0, 50.0, "SPEAKER_02"),
        ],
    )

    alice = _speaker(db_session, draft, "SPEAKER_01")
    assert (alice.display_name, alice.verified, alice.identity_source) == ("Alice", True, "human")
    for other in ("SPEAKER_00", "SPEAKER_02"):
        row = _speaker(db_session, draft, other)
        assert (row.display_name, row.verified) == (None, False), other


def test_a_name_that_stays_with_its_voice_is_left_as_it_is(db_session, draft, normal_user) -> None:
    _confirm(db_session, _speaker(db_session, draft, "SPEAKER_00"), "Alice", normal_user.id)
    _batch_save(
        db_session,
        draft,
        [
            ("a", 0.0, 10.0, "SPEAKER_00"),
            ("b", 10.0, 20.0, "SPEAKER_01"),
            ("c", 20.0, 30.0, "SPEAKER_00"),
        ],
    )
    assert _speaker(db_session, draft, "SPEAKER_00").display_name == "Alice"
    assert _speaker(db_session, draft, "SPEAKER_01").display_name is None


def test_a_suggestion_nobody_confirmed_is_never_carried(db_session, draft) -> None:
    guess = _speaker(db_session, draft, "SPEAKER_00")
    guess.suggested_name = "Bob"
    guess.suggestion_source = "voice_match"
    guess.confidence = 0.9
    db_session.commit()

    _batch_save(
        db_session,
        draft,
        [("a", 0.0, 10.0, "SPEAKER_00"), ("b", 10.0, 20.0, "SPEAKER_01")],
    )

    for label in ("SPEAKER_00", "SPEAKER_01"):
        row = _speaker(db_session, draft, label)
        assert (row.display_name, row.verified, row.profile_id) == (None, False, None)


def test_a_batch_speaker_that_only_brushes_the_voice_does_not_inherit_it(
    db_session, draft, normal_user
) -> None:
    _confirm(db_session, _speaker(db_session, draft, "SPEAKER_00"), "Alice", normal_user.id)
    # Alice spoke 0-10 and 20-30; this voice has 2 s inside that and 8 s outside it.
    _batch_save(
        db_session,
        draft,
        [
            ("a", 8.0, 10.0, "SPEAKER_05"),
            ("b", 10.0, 18.0, "SPEAKER_05"),
            ("c", 0.0, 8.0, "SPEAKER_06"),
        ],
    )
    assert _speaker(db_session, draft, "SPEAKER_05").display_name is None
    assert _speaker(db_session, draft, "SPEAKER_06").display_name == "Alice"


def test_a_draft_speaker_the_batch_pass_did_not_find_is_removed(db_session, draft) -> None:
    _batch_save(db_session, draft, [("a", 0.0, 30.0, "SPEAKER_00")])
    names = db_session.scalars(
        select(Speaker.name).where(Speaker.media_file_id == draft.media_file_id)
    ).all()
    assert list(names) == ["SPEAKER_00"]


def test_a_file_that_is_not_a_live_recording_keeps_its_rows_by_label(
    db_session, draft, normal_user
) -> None:
    from app.models.media import MediaFile

    _confirm(db_session, _speaker(db_session, draft, "SPEAKER_00"), "Alice", normal_user.id)
    db_session.get(MediaFile, draft.media_file_id).live = False
    db_session.commit()

    _batch_save(db_session, draft, [("a", 0.0, 30.0, "SPEAKER_00")])

    assert _speaker(db_session, draft, "SPEAKER_00").display_name == "Alice"
