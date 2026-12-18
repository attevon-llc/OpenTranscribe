"""``MediaMetadataMixin._extract_technical_metadata``: the engine probe of a staged download."""

from __future__ import annotations

from app.engine_client import media as engine_media
from app.engine_client._gen import engine_pb2 as pb
from app.services.media_sources.media_download_metadata import MediaMetadataMixin
from app.tasks.transcription import probe_metadata


def _probe_reply() -> engine_media.ProbedMedia:
    return engine_media.probed_media(
        pb.ProbeResponse(
            format_name="mov,mp4,m4a,3gp,3g2,mj2",
            duration_s=61.5,
            streams=[
                pb.MediaStream(
                    kind=pb.MEDIA_STREAM_KIND_VIDEO,
                    codec="h264",
                    width=1280,
                    height=720,
                    frame_rate=25.0,
                ),
                pb.MediaStream(
                    kind=pb.MEDIA_STREAM_KIND_AUDIO, codec="aac", sample_rate=44100, channels=2
                ),
            ],
        )
    )


def test_the_probe_of_the_presigned_object_fills_the_technical_fields(monkeypatch):
    seen: list[str] = []

    def probe(url: str) -> engine_media.ProbedMedia:
        seen.append(url)
        return _probe_reply()

    monkeypatch.setattr(
        "app.services.storage.minio_service.get_internal_presigned_url",
        lambda key, expires=3600: f"http://minio.test/{key}?sig",
    )
    monkeypatch.setattr(probe_metadata, "probe_source", probe)

    technical = MediaMetadataMixin()._extract_technical_metadata("media/7/clip.mp4")

    assert seen == ["http://minio.test/media/7/clip.mp4?sig"]
    assert technical["video_codec"] == "h264"
    assert (technical["width"], technical["height"]) == (1280, 720)
    assert technical["frame_rate"] == 25.0
    assert technical["duration"] == 61.5
    assert technical["audio_channels"] == 2


def test_an_unreadable_object_leaves_the_fields_empty(monkeypatch):
    monkeypatch.setattr(
        "app.services.storage.minio_service.get_internal_presigned_url",
        lambda key, expires=3600: "u",
    )
    monkeypatch.setattr(probe_metadata, "probe_source", lambda url: None)

    assert MediaMetadataMixin()._extract_technical_metadata("media/7/clip.mp4") == {}
