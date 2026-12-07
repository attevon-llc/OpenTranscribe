"""The live draft: generic speaker numbers become ``SPEAKER_XX``, nothing names anyone (issue #69)."""

from __future__ import annotations

import pytest

from app.engine_client._gen import engine_pb2 as pb
from app.internal_rpc.live_control import session_end_from_proto
from app.services.live.draft import DraftSegment
from app.services.live.draft import build_draft

pytestmark = pytest.mark.unit


def test_speakers_are_named_in_number_order_and_segments_sorted_by_time() -> None:
    draft = build_draft(
        [
            DraftSegment("later", 5.0, 6.0, speaker=12),
            DraftSegment("first", 0.0, 1.0, speaker=0),
            DraftSegment("middle", 2.0, 3.0, speaker=3),
        ],
        language="en",
    )
    assert [(s["text"], s["speaker"]) for s in draft["segments"]] == [
        ("first", "SPEAKER_00"),
        ("middle", "SPEAKER_03"),
        ("later", "SPEAKER_12"),
    ]
    assert draft["language"] == "en"


def test_a_segment_without_a_speaker_carries_no_speaker_key() -> None:
    draft = build_draft([DraftSegment("x", 0.0, 1.0)], language=None)
    assert "speaker" not in draft["segments"][0]


def test_the_wire_message_keeps_an_absent_speaker_absent() -> None:
    request = pb.SessionEndedRequest(
        reason="client_stop",
        archive_complete=True,
        object_key="live/f/audio.wav",
        bytes=10,
        tail_live_segments=[
            pb.LiveSegment(segment=pb.Segment(text="a", start_s=0, end_s=1), speaker=0),
            pb.LiveSegment(segment=pb.Segment(text="b", start_s=1, end_s=2)),
        ],
    )
    ended = session_end_from_proto(request)
    assert [s.speaker for s in ended.tail] == [0, None]


def test_an_incomplete_archive_is_reported_as_no_archive() -> None:
    request = pb.SessionEndedRequest(
        object_key="live/f/audio.wav", bytes=10, archive_complete=False
    )
    ended = session_end_from_proto(request)
    assert ended.object_key == "" and ended.size_bytes == 0
