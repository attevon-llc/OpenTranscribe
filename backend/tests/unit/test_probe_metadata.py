"""``probe_metadata``: the engine's probe as the fields a media file keeps.

Pure mapping over ``engine_media.ProbedMedia`` (what ``Media.Probe`` answers, built here from the
reply message so the real ``probed_media`` mapping is in the path), plus ``probe_source``'s rule
that a failing engine never fails the pipeline. The engine's own tests prove the probe reads real
containers (``ot-engine-audio/tests/ffmpeg_probe.rs``).
"""

from __future__ import annotations

import pytest

from app.engine_client import errors
from app.engine_client import media as engine_media
from app.engine_client._gen import engine_pb2 as pb
from app.tasks.transcription import probe_metadata
from app.tasks.transcription.metadata_extractor import get_important_metadata
from app.utils.audio_stream import audio_streams_from_probe


def _probed(**kwargs) -> engine_media.ProbedMedia:
    return engine_media.probed_media(pb.ProbeResponse(**kwargs))


VIDEO = pb.MediaStream(
    kind=pb.MEDIA_STREAM_KIND_VIDEO,
    index=0,
    codec="h264",
    width=1920,
    height=1080,
    frame_rate=29.97,
    frame_count=300,
)
AAC = pb.MediaStream(
    kind=pb.MEDIA_STREAM_KIND_AUDIO,
    index=1,
    codec="aac",
    sample_rate=48000,
    channels=2,
    bits_per_sample=16,
)
MOV = {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "format_long_name": "QuickTime / MOV"}


def test_a_video_gives_picture_sound_and_container_fields() -> None:
    probed = _probed(**MOV, duration_s=10.02, streams=[VIDEO, AAC], major_brand="isom")

    fields = probe_metadata.metadata_from_probe(probed)

    assert fields is not None
    assert (fields["ImageWidth"], fields["ImageHeight"], fields["VideoFrameRate"]) == (
        1920,
        1080,
        29.97,
    )
    assert (fields["VideoCodec"], fields["FrameCount"]) == ("h264", 300)
    assert (fields["AudioChannels"], fields["AudioSampleRate"], fields["AudioBitsPerSample"]) == (
        2,
        48000,
        16,
    )
    assert fields["Duration"] == 10.02
    assert fields["FileType"] == "MP4"
    # The real codec name claims AudioFormat; the container's long name is only the fallback.
    assert fields["AudioFormat"] == "aac"


def test_the_container_long_name_fills_audioformat_only_for_an_audio_less_container() -> None:
    fields = probe_metadata.metadata_from_probe(_probed(**MOV, streams=[VIDEO]))

    assert fields is not None and fields["AudioFormat"] == "QuickTime / MOV"


@pytest.mark.parametrize(
    ("name", "brand", "expected"),
    [
        ("mov,mp4,m4a,3gp,3g2,mj2", "isom", "MP4"),
        ("mov,mp4,m4a,3gp,3g2,mj2", "M4A ", "M4A"),
        ("mov,mp4,m4a,3gp,3g2,mj2", "qt  ", "MOV"),
        ("mov,mp4,m4a,3gp,3g2,mj2", None, "MP4"),
        ("wav", None, "WAV"),
        ("matroska,webm", None, "MKV"),
        ("mp3", None, "MP3"),
        ("ogg", None, "OGG"),
        ("some_new_demuxer,x", None, "SOME_NEW_DEMUXER"),
    ],
)
def test_the_file_type_names_the_container_for_the_file_list(name, brand, expected) -> None:
    kwargs = {"format_name": name}
    if brand is not None:
        kwargs["major_brand"] = brand
    assert probe_metadata.file_type_of(_probed(**kwargs)) == expected


def test_container_tags_become_dates_device_and_content_fields() -> None:
    probed = _probed(
        **MOV,
        tags={
            "creation_time": "2023-12-25T14:30:45.000000Z",
            "com.apple.quicktime.make": "Apple",
            "com.apple.quicktime.model": "iPhone 15",
            "TITLE": "Weekly sync",
            "artist": "Dana",
            "encoder": "Lavf61.1.100",
            "genre": "Meeting",
        },
    )

    important = get_important_metadata(probe_metadata.metadata_from_probe(probed) or {})

    assert important["CreateDate"] == "2023-12-25T14:30:45.000000Z"
    assert (important["DeviceManufacturer"], important["DeviceModel"]) == ("Apple", "iPhone 15")
    assert (important["Title"], important["Artist"]) == ("Weekly sync", "Dana")
    assert important["Software"] == "Lavf61.1.100"
    assert important["Genre"] == "Meeting"


@pytest.mark.parametrize(
    "placeholder",
    ["1970-01-01T00:00:00.000000Z", "0000-00-00 00:00:00", "not a date"],
)
def test_a_placeholder_creation_time_is_no_creation_date(placeholder) -> None:
    fields = probe_metadata.metadata_from_probe(_probed(**MOV, tags={"creation_time": placeholder}))

    assert fields is not None and "CreateDate" not in fields


def test_an_empty_probe_gives_no_fields_and_no_duration() -> None:
    probed = _probed(format_name="")

    assert probe_metadata.metadata_from_probe(probed) is None
    assert probe_metadata.container_duration(probed) is None


@pytest.mark.parametrize(("duration", "expected"), [(358.19, 358.19), (0.0, None)])
def test_only_a_positive_container_duration_counts(duration, expected) -> None:
    assert probe_metadata.container_duration(_probed(**MOV, duration_s=duration)) == expected


def test_the_audio_track_list_numbers_audio_streams_only_and_reads_language_and_default() -> None:
    probed = _probed(
        **MOV,
        streams=[
            VIDEO,
            pb.MediaStream(
                kind=pb.MEDIA_STREAM_KIND_AUDIO,
                index=1,
                codec="aac",
                channels=2,
                is_default=True,
                tags={"language": "por", "title": " Narração "},
            ),
            pb.MediaStream(
                kind=pb.MEDIA_STREAM_KIND_AUDIO,
                index=2,
                codec="ac3",
                channels=6,
                tags={"language": "und"},
            ),
        ],
    )

    assert audio_streams_from_probe(probed.streams) == [
        {
            "index": 0,
            "codec": "aac",
            "channels": 2,
            "language": "por",
            "title": "Narração",
            "default": True,
        },
        {
            "index": 1,
            "codec": "ac3",
            "channels": 6,
            "language": None,
            "title": None,
            "default": False,
        },
    ]


def test_a_file_with_no_audio_is_an_empty_track_list_not_none() -> None:
    assert audio_streams_from_probe(_probed(**MOV, streams=[VIDEO]).streams) == []


def test_a_failing_engine_is_no_probe_and_never_an_exception(monkeypatch) -> None:
    def refuse(source, *, timeout_s):
        raise errors.EngineBusyError("queue full", status="RESOURCE_EXHAUSTED")

    monkeypatch.setattr(engine_media, "probe", refuse)

    assert probe_metadata.probe_source("https://objects.example/media/a.mp4?sig") is None
    assert probe_metadata.probe_source("") is None


def test_a_video_streams_display_aspect_ratio_reaches_the_media_file_column() -> None:
    from app.models.media import MediaFile
    from app.tasks.transcription.metadata_extractor import update_media_file_metadata

    wide = pb.MediaStream()
    wide.CopyFrom(VIDEO)
    wide.display_aspect_ratio = "16:9"
    probed = _probed(**MOV, streams=[wide, AAC])

    fields = probe_metadata.metadata_from_probe(probed)
    media_file = MediaFile()
    update_media_file_metadata(media_file, fields or {}, content_type="video/mp4")

    assert fields is not None and fields["AspectRatio"] == "16:9"
    assert media_file.aspect_ratio == "16:9"


def test_a_stream_without_a_display_aspect_ratio_gives_no_aspect_field() -> None:
    fields = probe_metadata.metadata_from_probe(_probed(**MOV, streams=[VIDEO, AAC]))

    assert fields is not None and "AspectRatio" not in fields


@pytest.mark.parametrize(
    ("tags", "expected"),
    [
        # An iPhone's QuickTime tag, with altitude.
        (
            {"com.apple.quicktime.location.ISO6709": "+37.3861-122.0839+012.345/"},
            (37.3861, -122.0839),
        ),
        # An MP4 or 3GP muxer's plain ``location``.
        (
            {"location": "+48.8584+002.2945/", "location-eng": "+48.8584+002.2945/"},
            (48.8584, 2.2945),
        ),
    ],
)
def test_the_container_location_tag_becomes_gps_fields_kept_in_important_metadata(
    tags, expected
) -> None:
    fields = probe_metadata.metadata_from_probe(_probed(**MOV, tags=tags))
    important = get_important_metadata(fields or {})

    assert (important["GPSLatitude"], important["GPSLongitude"]) == pytest.approx(expected)


def test_a_location_tag_that_is_not_a_place_gives_no_gps_fields() -> None:
    fields = probe_metadata.metadata_from_probe(_probed(**MOV, tags={"location": "Cupertino"}))

    assert fields is not None and "GPSLatitude" not in fields
