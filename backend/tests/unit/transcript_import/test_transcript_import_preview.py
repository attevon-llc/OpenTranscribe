"""The import preview reports how many cues share the same span and text (they are separated by
a millisecond when written), so the person sees the count before the file is queued."""

import pytest

from app.services.transcript_import.service import ImportRequest
from app.services.transcript_import.service import parse_import
from app.services.transcript_import.service import preview_of

pytestmark = pytest.mark.unit

SRT = (
    b"1\n00:00:01,000 --> 00:00:02,000\nYeah.\n\n"
    b"2\n00:00:01,000 --> 00:00:02,000\nYeah.\n\n"
    b"3\n00:00:01,000 --> 00:00:02,000\nYeah.\n\n"
    b"4\n00:00:03,000 --> 00:00:04,000\nSomething else.\n"
)


def _preview(data: bytes):
    request = ImportRequest(format="srt", filename="a.srt")
    return preview_of(parse_import(data, request, meeting_id="m"))


def test_cues_with_the_same_span_and_text_are_counted():
    assert _preview(SRT).duplicate_cues == 2


def test_a_clean_file_has_no_duplicate_cues():
    clean = b"1\n00:00:01,000 --> 00:00:02,000\nOne.\n\n2\n00:00:03,000 --> 00:00:04,000\nTwo.\n"
    assert _preview(clean).duplicate_cues == 0
