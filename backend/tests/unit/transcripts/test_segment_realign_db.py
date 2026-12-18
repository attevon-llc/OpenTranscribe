"""The two statements of the segment re-alignment, against a real database."""

from __future__ import annotations

from sqlalchemy import null
from sqlalchemy import text

from app.models.transcript_segment import TranscriptSegment
from app.services.transcripts.transcript_realign import repository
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


def test_a_sql_null_and_a_json_null_both_read_as_cleared_and_an_empty_list_does_not(
    db_session,
):
    # The edit route clears through the ORM, which stores JSON null; older writers left SQL NULL.
    sql_null, _ = _segment(db_session, words=null())
    json_null, _ = _segment(db_session, words=None)
    not_realigned, _ = _segment(db_session, words=[])
    assert (
        db_session.execute(
            text("SELECT words IS NULL FROM transcript_segment WHERE id = :id"),
            {"id": json_null.id},
        ).scalar_one()
        is False
    ), "the ORM stores JSON null here; this test relies on it"

    for row, cleared in ((sql_null, True), (json_null, True), (not_realigned, False)):
        target = repository.read_target(db_session, str(row.uuid))
        assert target is not None
        assert target.words_cleared is cleared
    target = repository.read_target(db_session, str(sql_null.uuid))
    assert target is not None
    assert repository.write_words(db_session, target, WORDS) is True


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
