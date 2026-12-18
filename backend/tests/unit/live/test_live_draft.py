"""The live draft: generic speaker numbers become ``SPEAKER_XX``, nothing names anyone (issue #69)."""

from __future__ import annotations

import pytest

from app.engine_client._gen import engine_pb2 as pb
from app.internal_rpc.live_control import session_end_from_proto
from app.services.live.draft import DraftSegment
from app.services.live.draft import build_draft
from app.services.live.draft import merge_tail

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


def test_a_tail_without_a_relabel_is_appended_to_the_checkpoints() -> None:
    stored = [DraftSegment("a", 0.0, 1.0, speaker=1), DraftSegment("b", 1.5, 2.0, speaker=2)]
    tail = [DraftSegment("c", 2.5, 3.0, speaker=1)]
    assert merge_tail(stored, tail) == [*stored, *tail]


def test_a_relabelled_tail_replaces_the_checkpointed_segments_from_its_first_start() -> None:
    # Speaker 2 was merged into 1 after "b" was checkpointed: the engine re-sends "b" onwards.
    stored = [
        DraftSegment("a", 0.0, 1.0, speaker=1),
        DraftSegment("b", 1.5, 2.0, speaker=2),
        DraftSegment("c", 2.5, 3.0, speaker=2),
    ]
    tail = [
        DraftSegment("b", 1.5, 2.0, speaker=1),
        DraftSegment("c", 2.5, 3.0, speaker=1),
        DraftSegment("d", 3.5, 4.0, speaker=1),
    ]
    merged = merge_tail(stored, tail)
    assert [(s.text, s.speaker) for s in merged] == [("a", 1), ("b", 1), ("c", 1), ("d", 1)]


def test_no_tail_keeps_every_checkpointed_segment() -> None:
    stored = [DraftSegment("a", 0.0, 1.0, speaker=1)]
    assert merge_tail(stored, []) == stored


def test_a_segments_archive_names_no_object_and_carries_the_engines_report() -> None:
    request = pb.SessionEndedRequest(
        reason="client_stop",
        archive_layout=pb.ARCHIVE_LAYOUT_SEGMENTS,
        object_key="live-parts/f/",
        archive_complete=False,
        total_samples=480_000,
        segments=3,
        pcm_sha256="ab" * 32,
        holes=[pb.ArchiveHole(first_sample=160_000, samples=160_000)],
    )
    ended = session_end_from_proto(request)
    assert (ended.object_key, ended.size_bytes, ended.sha256) == ("", 0, "")
    assert ended.report is not None
    assert (ended.report.total_samples, ended.report.segments, ended.report.holes) == (
        480_000,
        3,
        ((160_000, 160_000),),
    )
    assert ended.report.pcm_sha256 == "ab" * 32 and ended.report.complete is False


def test_an_unspecified_layout_is_the_legacy_multipart_archive() -> None:
    request = pb.SessionEndedRequest(
        object_key="live/f/audio.wav", bytes=10, sha256="cd", archive_complete=True
    )
    ended = session_end_from_proto(request)
    assert request.archive_layout == pb.ARCHIVE_LAYOUT_UNSPECIFIED
    assert (ended.object_key, ended.size_bytes, ended.report) == ("live/f/audio.wav", 10, None)


def test_a_revoked_session_keeps_no_archive_in_any_layout() -> None:
    for layout in (pb.ARCHIVE_LAYOUT_SEGMENTS, pb.ARCHIVE_LAYOUT_MULTIPART_WAV):
        request = pb.SessionEndedRequest(
            reason="revoked", archive_layout=layout, object_key="x", archive_complete=True
        )
        ended = session_end_from_proto(request)
        assert (ended.object_key, ended.report) == ("", None)
