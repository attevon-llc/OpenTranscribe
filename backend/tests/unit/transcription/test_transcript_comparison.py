"""Tests for ``export_word_reference`` in ``app.services.transcription.transcript_comparison``.

It touches the real DB (via the savepoint-isolated ``db_session`` fixture) and the filesystem
(via ``tmp_path``), so these write real rows and read the JSON back off disk.
"""

from __future__ import annotations

import json
import uuid as uuid_pkg

from fixtures.media_rows import add_media_file

from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.transcript_segment import TranscriptSegment
from app.services.transcription.transcript_comparison import export_word_reference


def _make_media_file(db_session, user_id: int) -> MediaFile:
    row: MediaFile = add_media_file(
        db_session, user_id, prefix="comparison-fixture", file_size=1000
    )
    return row


# ---------------------------------------------------------------------------
# export_word_reference — real DB + filesystem, plus the RTTM conversion
# ---------------------------------------------------------------------------


class TestExportWordReference:
    def test_exports_word_level_reference_and_drops_untimed_words(
        self, db_session, normal_user, tmp_path
    ):
        media_file = _make_media_file(db_session, int(normal_user.id))
        speaker = Speaker(
            uuid=uuid_pkg.uuid4(),
            name="SPEAKER_00",
            display_name="Alice",
            user_id=normal_user.id,
            media_file_id=media_file.id,
        )
        db_session.add(speaker)
        db_session.commit()
        db_session.refresh(speaker)

        seg = TranscriptSegment(
            uuid=uuid_pkg.uuid4(),
            media_file_id=media_file.id,
            speaker_id=speaker.id,
            start_time=0.0,
            end_time=2.0,
            text="hello there friend",
            words=[
                {"word": "hello", "start": 0.0, "end": 0.4},
                {"word": "there", "start": 0.4, "end": 0.8},
                # No timing at all -> must be dropped entirely.
                {"word": "friend"},
            ],
        )
        db_session.add(seg)
        db_session.commit()

        words_path = tmp_path / "reference.words.json"
        rttm_path = tmp_path / "reference.rttm"

        result = export_word_reference(db_session, media_file.id, str(words_path), str(rttm_path))

        assert result["word_count"] == 2
        assert result["speaker_count"] == 1
        assert result["words_json"] == str(words_path)
        assert result["rttm"] == str(rttm_path)

        on_disk_words = json.loads(words_path.read_text())
        assert on_disk_words == [
            {"start": 0.0, "end": 0.4, "word": "hello", "speaker": "Alice"},
            {"start": 0.4, "end": 0.8, "word": "there", "speaker": "Alice"},
        ]

        # The two words are 0.4-0.8, consecutive, same speaker, gap 0.0 <= 0.5 ->
        # collapsed into a single RTTM SPEAKER line spanning 0.0 to 0.8.
        rttm_text = rttm_path.read_text()
        assert (
            rttm_text == f"SPEAKER file_{media_file.id} 1 0.000 0.800 <NA> <NA> Alice <NA> <NA>\n"
        )

    def test_speaker_name_falls_back_to_name_when_no_display_name(
        self, db_session, normal_user, tmp_path
    ):
        media_file = _make_media_file(db_session, int(normal_user.id))
        speaker = Speaker(
            uuid=uuid_pkg.uuid4(),
            name="SPEAKER_01",
            display_name=None,
            user_id=normal_user.id,
            media_file_id=media_file.id,
        )
        db_session.add(speaker)
        db_session.commit()
        db_session.refresh(speaker)

        seg = TranscriptSegment(
            uuid=uuid_pkg.uuid4(),
            media_file_id=media_file.id,
            speaker_id=speaker.id,
            start_time=0.0,
            end_time=1.0,
            text="hi",
            words=[{"word": "hi", "start": 0.0, "end": 0.3}],
        )
        db_session.add(seg)
        db_session.commit()

        words_path = tmp_path / "words.json"
        result = export_word_reference(db_session, media_file.id, str(words_path))

        assert result["rttm"] is None  # out_rttm not provided
        on_disk = json.loads(words_path.read_text())
        assert on_disk == [{"start": 0.0, "end": 0.3, "word": "hi", "speaker": "SPEAKER_01"}]

    def test_no_segments_exports_empty_word_list(self, db_session, normal_user, tmp_path):
        media_file = _make_media_file(db_session, int(normal_user.id))
        words_path = tmp_path / "empty_words.json"

        result = export_word_reference(db_session, media_file.id, str(words_path))

        assert result["word_count"] == 0
        assert result["speaker_count"] == 0
        assert json.loads(words_path.read_text()) == []
