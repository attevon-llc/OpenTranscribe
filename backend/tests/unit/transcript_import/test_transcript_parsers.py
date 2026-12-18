"""Transcript import parsers (#797): SRT / WebVTT / SBV through webvtt-py, OpenTranscribe JSON v1.

Pure functions of bytes, so no stack is needed. Each edge case is one a real export has hit:
a byte-order mark, CRLF, overlapping cues, ``-->`` inside cue text, ``end < start``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services.transcript_import import rows
from app.services.transcript_import.parsers.base import ParseHints
from app.services.transcript_import.parsers.base import TranscriptParseError
from app.services.transcript_import.parsers.registry import FORMATS
from app.services.transcript_import.parsers.registry import PARSERS
from app.services.transcript_import.parsers.registry import get_parser
from app.services.transcript_import.parsers.registry import supported_formats

FIXTURES = Path(__file__).resolve().parent.parent.parent / "fixtures" / "transcript_import"
NAMED = ParseHints(speaker_prefix_names=True)


def parse(fmt: str, data: bytes | str, hints: ParseHints | None = None):
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return get_parser(fmt).parse(raw, hints=hints or ParseHints())


def srt(*cues: tuple[str, str, str], eol: str = "\n") -> str:
    blocks = [
        f"{i}{eol}{a} --> {b}{eol}{text.replace(chr(10), eol)}"
        for i, (a, b, text) in enumerate(cues, 1)
    ]
    return (eol * 2).join(blocks) + eol


class TestRegistry:
    def test_every_documented_format_has_a_parser(self):
        assert [f.token for f in supported_formats()] == ["srt", "vtt", "sbv", "ot_json"]

    def test_the_ui_description_and_the_parsers_cover_the_same_formats(self):
        assert set(FORMATS) == set(PARSERS)
        assert all(f.token == key and f.extensions for key, f in FORMATS.items())

    def test_an_unknown_format_is_a_key_error_not_a_guess(self):
        with pytest.raises(KeyError):
            get_parser("docx")


class TestFixtures:
    def test_srt_with_name_prefixes(self):
        doc = parse("srt", (FIXTURES / "meeting.srt").read_bytes(), NAMED)
        assert [(t.speaker, t.start, t.end) for t in doc.turns] == [
            ("Alice", 1.0, 3.5),
            ("Bob", 3.5, 6.0),
            ("Alice", 6.0, 8.0),
        ]
        assert doc.turns[1].text == "Thanks. Two items today, the launch and the budget."
        assert doc.speakers == ["Alice", "Bob"]
        assert doc.timing.is_real and doc.duration == 8.0

    def test_vtt_voice_spans_give_the_speakers_without_any_option(self):
        doc = parse("vtt", (FIXTURES / "meeting.vtt").read_bytes())
        assert doc.speakers == ["Alice", "Bob"]
        assert doc.turns[1].text == "Thanks. Two items today, the launch and the budget."

    def test_sbv_has_no_speaker_so_everything_is_one_labelled_speaker(self):
        doc = parse("sbv", (FIXTURES / "meeting.sbv").read_bytes())
        assert doc.speakers == ["Speaker"]
        assert [(t.start, t.end) for t in doc.turns] == [(1.0, 3.5), (3.5, 6.0)]

    def test_ot_json_v1_ignores_comments_and_titles_from_the_filename(self):
        doc = parse("ot_json", (FIXTURES / "meeting.json").read_bytes())
        assert doc.title == "weekly-sync.mp4"
        assert doc.speakers == ["Alice", "Bob"]
        assert len(doc.turns) == 2

    def test_an_explicit_title_beats_the_filename(self):
        doc = parse("ot_json", (FIXTURES / "meeting.json").read_bytes(), ParseHints(title="Q3"))
        assert doc.title == "Q3"


class TestEncodingAndLineEndings:
    def test_utf8_bom_and_crlf_are_tolerated(self):
        data = b"\xef\xbb\xbf" + srt(("00:00:01,000", "00:00:02,000", "Hello"), eol="\r\n").encode()
        doc = parse("srt", data)
        assert [t.text for t in doc.turns] == ["Hello"]
        assert doc.turns[0].start == 1.0

    def test_bom_on_vtt_does_not_hide_the_header(self):
        data = b"\xef\xbb\xbfWEBVTT\r\n\r\n00:01.000 --> 00:02.000\r\nHi\r\n"
        assert [t.text for t in parse("vtt", data).turns] == ["Hi"]

    def test_non_utf8_bytes_are_a_parse_error_unless_an_encoding_is_declared(self):
        data = srt(("00:00:01,000", "00:00:02,000", "café")).encode("latin-1")
        with pytest.raises(TranscriptParseError):
            parse("srt", data)
        assert parse("srt", data, ParseHints(encoding="latin-1")).turns[0].text == "café"

    def test_json_bom_is_tolerated(self):
        body = json.dumps({"segments": [{"start_time": 0, "end_time": 1, "text": "x"}]})
        assert len(parse("ot_json", b"\xef\xbb\xbf" + body.encode()).turns) == 1


class TestTimings:
    def test_overlapping_cues_are_kept_and_ordered_by_time(self):
        doc = parse(
            "srt",
            srt(
                ("00:00:01,000", "00:00:05,000", "first"),
                ("00:00:03,000", "00:00:04,000", "inside the first"),
            ),
        )
        assert [(t.start, t.end) for t in doc.turns] == [(1.0, 5.0), (3.0, 4.0)]
        segments, _, nudged = rows.build_segment_rows(doc, "")
        assert [s["text"] for s in segments] == ["first", "inside the first"]
        assert nudged == 0

    def test_end_before_start_keeps_the_onset_and_the_text_and_is_reported(self):
        doc = parse("srt", srt(("00:00:05,000", "00:00:02,000", "backwards")))
        turn = doc.turns[0]
        assert (turn.start, turn.end, turn.text) == (5.0, 5.0, "backwards")
        assert doc.extra["parse_warnings"] == {"end_before_start": 1}

    def test_identical_cues_are_separated_by_the_shared_duplicate_rule(self):
        doc = parse(
            "srt",
            srt(
                ("00:00:01,000", "00:00:02,000", "Yeah."),
                ("00:00:01,000", "00:00:02,000", "Yeah."),
            ),
        )
        _, _, nudged = rows.build_segment_rows(doc, "")
        assert nudged == 1

    def test_ot_json_times_are_bounded(self):
        body = json.dumps({"segments": [{"start_time": 0, "end_time": 9e9, "text": "x"}]})
        with pytest.raises(TranscriptParseError):
            parse("ot_json", body)


class TestCueText:
    def test_a_literal_arrow_in_srt_text_stays_text(self):
        doc = parse("srt", srt(("00:00:01,000", "00:00:02,000", "step A --> step B")))
        assert doc.turns[0].text == "step A --> step B"

    def test_a_vtt_cue_with_an_arrow_in_its_text_is_dropped_and_counted(self):
        vtt = "WEBVTT\n\n00:01.000 --> 00:02.000\nfine\n\n00:03.000 --> 00:04.000\n<v Bob>a --> b\n"
        doc = parse("vtt", vtt)
        assert [t.text for t in doc.turns] == ["fine"]
        assert doc.extra["parse_warnings"]["cues_skipped_invalid"] == 1

    def test_tags_are_stripped_and_character_references_resolved(self):
        doc = parse("vtt", "WEBVTT\n\n00:01.000 --> 00:02.000\n<i>R&amp;D</i> is <b>up</b>\n")
        assert doc.turns[0].text == "R&D is up"

    def test_cue_lines_are_joined_with_one_space(self):
        doc = parse("srt", srt(("00:00:01,000", "00:00:02,000", "one\ntwo\n  three")))
        assert doc.turns[0].text == "one two three"

    def test_a_cue_with_no_text_is_dropped_and_counted(self):
        vtt = "WEBVTT\n\n00:01.000 --> 00:02.000\n<b></b>\n\n00:03.000 --> 00:04.000\nreal\n"
        doc = parse("vtt", vtt)
        assert [t.text for t in doc.turns] == ["real"]
        assert doc.extra["parse_warnings"] == {"empty_text": 1}


class TestSpeakers:
    def test_voice_spans_name_the_speaker(self):
        doc = parse("vtt", "WEBVTT\n\n00:01.000 --> 00:02.000\n<v Dana Lee>Hello.</v>\n")
        assert doc.speakers == ["Dana Lee"]

    def test_several_voices_in_one_cue_become_one_turn_each_sharing_the_span(self):
        vtt = "WEBVTT\n\n00:01.000 --> 00:03.000\n<v Ann>Hi.</v>\n<v Ben>Hello.</v>\n"
        doc = parse("vtt", vtt)
        assert [(t.speaker, t.text, t.start, t.end) for t in doc.turns] == [
            ("Ann", "Hi.", 1.0, 3.0),
            ("Ben", "Hello.", 1.0, 3.0),
        ]

    def test_without_the_option_a_name_prefix_is_just_text(self):
        doc = parse("srt", srt(("00:00:01,000", "00:00:02,000", "Alice: hello")))
        assert doc.speakers == ["Speaker"]
        assert doc.turns[0].text == "Alice: hello"

    def test_name_prefix_is_split_off_when_asked(self):
        doc = parse("srt", srt(("00:00:01,000", "00:00:02,000", "Alice: hello")), NAMED)
        assert (doc.turns[0].speaker, doc.turns[0].text) == ("Alice", "hello")

    @pytest.mark.parametrize(
        "line",
        [
            "10:30 sharp we begin",  # starts with a digit
            "The reason, one two three four five six: seven",  # too many words to be a name
            "https://example.com/x",  # no whitespace after the colon
            "Note:no space",
        ],
    )
    def test_lines_that_are_not_names_are_not_split(self, line):
        doc = parse("srt", srt(("00:00:01,000", "00:00:02,000", line)), NAMED)
        assert doc.turns[0].text == line
        assert doc.speakers == ["Speaker"]

    def test_an_unprefixed_cue_continues_the_previous_speaker_in_prefix_mode(self):
        doc = parse(
            "srt",
            srt(
                ("00:00:01,000", "00:00:02,000", "Alice: first part"),
                ("00:00:02,000", "00:00:03,000", "second part"),
            ),
            NAMED,
        )
        assert doc.speakers == ["Alice"]

    def test_the_label_is_used_verbatim_not_normalized(self):
        doc = parse("srt", srt(("00:00:01,000", "00:00:02,000", "Dr. Sarah Chen: hi")), NAMED)
        assert doc.speakers == ["Dr. Sarah Chen"]


class TestMalformed:
    @pytest.mark.parametrize("fmt", ["srt", "vtt", "sbv", "ot_json"])
    def test_garbage_is_a_parse_error_not_a_crash(self, fmt):
        with pytest.raises(TranscriptParseError):
            parse(fmt, b"\x00\x01 this is not a transcript")

    def test_a_vtt_without_the_header_is_rejected(self):
        with pytest.raises(TranscriptParseError):
            parse("vtt", "00:01.000 --> 00:02.000\nHi\n")

    def test_an_empty_caption_file_has_no_transcript_text(self):
        with pytest.raises(TranscriptParseError, match="no transcript text"):
            parse("vtt", "WEBVTT\n")

    def test_the_error_never_echoes_file_content(self):
        secret = "S3CRET-TOKEN-123"
        with pytest.raises(TranscriptParseError) as caught:
            parse("ot_json", json.dumps({"segments": [{"text": secret}]}))
        assert secret not in str(caught.value)

    def test_json_with_the_wrong_shape_is_rejected(self):
        with pytest.raises(TranscriptParseError):
            parse("ot_json", json.dumps({"segments": "nope"}))
