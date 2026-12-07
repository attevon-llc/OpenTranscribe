"""The facts the playback decision reads, from the engine's probe of the original.

Since v0.8.0 the backend image ships no ffmpeg or ffprobe: the engine's ``MediaService.Probe``
runs ffprobe in its sandboxed child (DR-4) and answers its ``-show_format -show_streams`` JSON as
a ``ProbeResponse`` (``engine_client.media``). :func:`media_probe` maps that answer onto
:class:`~app.services.playback.decision.MediaProbe`; :func:`probe_original` asks the engine for a
URL it may read. The tables in ``decision`` are unchanged: they were keyed on ffprobe's own names
(``format_name``, ``codec_name``, ``profile``, ``level``, ``pix_fmt``), which the engine passes on
as ffprobe printed them (``ot-engine-audio/tests/ffmpeg_media.rs`` compares the two).
"""

from __future__ import annotations

from typing import Final

from app.engine_client import media as engine_media
from app.services.playback.decision import MediaProbe

#: Deadline of a probe for the playback profile, every gRPC retry included
#: (``engine_client.client._RETRY_CONFIG``). A probe reads the container header only.
PROBE_TIMEOUT_SECONDS: Final = 60.0


def _picture(probed: engine_media.ProbedMedia) -> engine_media.ProbedStream | None:
    """The first real video stream: cover art (an attached picture) is not one."""
    return next(
        (s for s in probed.streams if s.kind == "video" and not s.is_attached_picture), None
    )


def media_probe(probed: engine_media.ProbedMedia) -> MediaProbe:
    """The :class:`MediaProbe` of an engine probe. Pure.

    The first audio stream and the first video stream that is not an attached picture are the
    ones judged, so an MP3 or M4A with cover art plays as the audio it is.
    """
    audio = probed.first("audio")
    video = _picture(probed)
    formats = frozenset(
        part.strip().lower() for part in probed.format_name.split(",") if part.strip()
    )
    return MediaProbe(
        formats=formats,
        audio_codec=audio.codec.lower() if audio and audio.codec else None,
        video_codec=video.codec.lower() if video and video.codec else None,
        major_brand=probed.major_brand,
        channels=audio.channels if audio else None,
        sample_rate=audio.sample_rate if audio else None,
        duration=probed.duration,
        width=video.width if video else None,
        height=video.height if video else None,
        fps=round(video.frame_rate, 3) if video and video.frame_rate else None,
        video_profile=video.profile if video else None,
        video_level=video.level if video else None,
        pix_fmt=video.pix_fmt.lower() if video and video.pix_fmt else None,
        audio_profile=audio.profile if audio else None,
    )


def probe_original(url: str, *, timeout_s: float = PROBE_TIMEOUT_SECONDS) -> MediaProbe:
    """Probe the original behind a presigned ``url`` in the engine.

    Raises:
        MediaUnavailableError: No engine serves ``media.probe``.
        EngineError: The call failed; ``EngineMediaError`` for a file that is no media.
    """
    probed = engine_media.probe(engine_media.presigned_source(url), timeout_s=timeout_s)
    return media_probe(probed)
