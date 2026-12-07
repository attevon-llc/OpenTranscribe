"""The two statements of the segment re-alignment, against a real database."""

from __future__ import annotations

from app.models.media import TranscriptSegment
from app.services.transcript_realign import repository
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_user

WORDS = [{"word": "Hi", "start": 1.0, "end": 1.5, "probability": 0.0}]


def _segment(db, text="Hi", words=None):
    owner = make_user(db, "realign")
    media = make_file(db, owner)
    media.language = "en"
    row = TranscriptSegment(
        media_file_id=media.id, start_time=1.0, end_time=2.0, text=text, words=words
    )
    db.add(row)
    db.commit()
    return row, media


def test_the_target_carries_the_audio_location_and_whether_the_words_are_cleared(db_session):
    row, media = _segment(db_session)
    target = repository.read_target(db_session, str(row.uuid))
    assert target is not None
    assert target.words_cleared is True
    assert (target.text, target.start_s, target.end_s) == ("Hi", 1.0, 2.0)
    assert target.storage_path == media.storage_path and target.language == "en"
    assert repository.read_target(db_session, "00000000-0000-0000-0000-000000000000") is None


def test_words_are_written_only_while_the_text_is_unchanged_and_no_words_exist(db_session):
    row, _ = _segment(db_session)
    target = repository.read_target(db_session, str(row.uuid))
    assert target is not None
    row.text = "Hi there"  # a newer edit landed while the engine worked
    db_session.commit()
    assert repository.write_words(db_session, target, WORDS) is False

    row.text = "Hi"
    db_session.commit()
    assert repository.write_words(db_session, target, WORDS) is True
    db_session.refresh(row)
    assert row.words == WORDS
    assert repository.write_words(db_session, target, []) is False  # timings are never replaced
