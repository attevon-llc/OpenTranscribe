"""Browser playback renditions for media the browser cannot decode.

Every upload format is accepted and transcribed, but some originals do not play in
Firefox or Chromium (issue #1044's matrix, extended here). Instead of refusing them,
preprocessing probes the original and, when it will not play, queues
``media.create_playback_rendition``. That task encodes an AAC/M4A copy that every
mainstream browser plays and stores it next to the original. ``media_file.playback_path``
names the copy, ``/stream-url`` serves it, and the original is kept for download.

Two cases get a rendition:

* **convert_audio**: an audio file whose container or codec no browser decodes (AIFF,
  WMA, ALAC-in-M4A, AC-3, MP2, ADPCM WAV). The rendition is a full replacement for
  playback.
* **audio_only_preview**: a video whose picture no browser decodes (AVI, WMV, MPEG-PS/TS,
  FLV, 3GP, MPEG-4 Part 2, Theora, ProRes). Transcoding video is costly, and is tracked
  separately. Only the audio track is rendered, and the player says the video preview is
  unavailable.

Playable originals get nothing: no encode, no stored copy, no extra object. The playability
tables below were measured with Playwright Firefox and Chromium against real
ffmpeg-generated files. An entry is "playable" only when both browsers played it with
sound (and, for video, with a picture). Anything not listed gets a rendition. That is the
safe direction: an unneeded rendition still plays, while a missing one leaves the player
stuck at 00:00.
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass

from app.engine_client import media as engine_media
from app.engine_client.errors import EngineError
from app.utils.audio_stream import effective_audio_index
from app.utils.media_types import normalize_media_content_type

logger = logging.getLogger(__name__)

#: Every rendition is AAC in an MP4 (M4A) container. Firefox, Chromium, Safari and Edge
#: all play it, which Opus-in-Ogg cannot claim for older Safari.
RENDITION_CONTENT_TYPE = "audio/mp4"
RENDITION_SUFFIX = ".playback.m4a"
RENDITION_AUDIO_BITRATE_KBPS = 128

PROBE_TIMEOUT_SECONDS = 120
#: Lifetime of the presigned URL the engine reads the original by: the probe and the whole
#: encode of a long file must fit in it (the engine reads to the end while encoding).
RENDITION_SOURCE_URL_EXPIRE_SECONDS = 6 * 3600
#: Encode timeout floor. The measured cost is ~1 minute of CPU per hour of audio (the
#: engine's ``-aac_coder fast``), so the budget is scaled by duration on top of this.
ENCODE_TIMEOUT_FLOOR_SECONDS = 600


class PlaybackNeed(enum.StrEnum):
    """What an original needs before a browser can play it."""

    NONE = "none"
    CONVERT_AUDIO = "convert_audio"
    AUDIO_ONLY_PREVIEW = "audio_only_preview"


class PlaybackMode(enum.StrEnum):
    """What ``/stream-url`` is serving. Returned to the player as ``playback``."""

    ORIGINAL = "original"
    CONVERTED = "converted"
    AUDIO_ONLY = "audio_only"


# ffprobe reports ISO-BMFF (MP4/MOV/M4A/3GP) as "mov,mp4,m4a,3gp,3g2,mj2", Matroska and
# WebM as "matroska,webm". The first matching family below wins.
_ISO_BMFF = "mp4"
_MATROSKA = "matroska"

#: Audio codecs both browsers play, per container family (measured).
_PLAYABLE_AUDIO: dict[str, frozenset[str]] = {
    "mp3": frozenset({"mp3"}),
    "aac": frozenset({"aac"}),
    "flac": frozenset({"flac"}),
    "ogg": frozenset({"vorbis", "opus", "flac"}),
    # Every PCM layout tested plays, and so do mu-law, A-law and MP3-in-WAV.
    # IMA/MS ADPCM does not play.
    "wav": frozenset(
        {
            "pcm_u8",
            "pcm_s16le",
            "pcm_s24le",
            "pcm_s32le",
            "pcm_f32le",
            "pcm_mulaw",
            "pcm_alaw",
            "mp3",
        }
    ),
    # ALAC in M4A fails in both browsers.
    _ISO_BMFF: frozenset({"aac", "mp3", "flac", "opus"}),
    # FLAC and MP3 in Matroska play in Chromium but not in Firefox.
    _MATROSKA: frozenset({"aac", "opus", "vorbis"}),
}

#: Containers whose video both browsers decode. AVI, ASF/WMV, FLV, MPEG-PS/TS and Ogg
#: (Theora) are absent: neither browser opens them, or neither shows a picture.
_PLAYABLE_VIDEO_CONTAINERS = frozenset({_ISO_BMFF, _MATROSKA})

#: Video codecs both browsers decode. HEVC is kept as playable on purpose: Safari, Edge
#: and hardware-backed Chrome play it, and an audio-only rendition would take the picture
#: away from them. Playwright's Chromium build has no HEVC, so Linux Chromium users
#: without hardware decode don't get a picture. That is tracked with the video-transcode
#: follow-up.
_PLAYABLE_VIDEO_CODECS = frozenset({"h264", "vp8", "vp9", "av1", "hevc"})


@dataclass(frozen=True)
class MediaProbe:
    """The facts about an original that decide whether a browser plays it."""

    formats: frozenset[str]
    audio_codec: str | None
    video_codec: str | None
    major_brand: str | None = None
    channels: int | None = None
    sample_rate: int | None = None
    duration: float | None = None

    @property
    def family(self) -> str | None:
        """The container family used as the key into the playability tables."""
        if "mp4" in self.formats or "mov" in self.formats:
            return _ISO_BMFF
        if "matroska" in self.formats or "webm" in self.formats:
            return _MATROSKA
        for name in ("mp3", "aac", "flac", "ogg", "wav"):
            if name in self.formats:
                return name
        return None


@dataclass(frozen=True)
class PlaybackSource:
    """What the player should load for a media file."""

    object_name: str
    content_type: str
    mode: PlaybackMode


def _audio_plays(probe: MediaProbe) -> bool:
    family = probe.family
    if family is None or probe.audio_codec is None:
        return False
    return probe.audio_codec in _PLAYABLE_AUDIO.get(family, frozenset())


def _video_plays(probe: MediaProbe) -> bool:
    family = probe.family
    if family not in _PLAYABLE_VIDEO_CONTAINERS or probe.video_codec is None:
        return False
    # 3GP shares ffprobe's ISO-BMFF format name. Firefox refuses a 3GP video even when
    # it holds H.264, so the major brand is what tells it apart.
    if (probe.major_brand or "").lower().startswith("3g"):
        return False
    return probe.video_codec in _PLAYABLE_VIDEO_CODECS


def classify_playback(probe: MediaProbe, audio_stream_index: int | None = None) -> PlaybackNeed:
    """Decide what a probed original needs before both browsers can play it. Pure.

    A file with a real video stream is judged on its picture: if the picture cannot be
    shown, and there is audio, it gets an audio-only preview. A video whose picture
    plays but whose audio codec does not (AC-3 in MKV, PCM or ALAC in MOV) is left
    alone. Swapping its picture for sound would be a product decision, and remuxing the
    audio is part of the video-transcode follow-up.

    A file with no video stream (cover art does not count) is judged as audio, whatever
    its declared type says.

    A browser plays a container's default audio track and offers no way to pick another, so a
    file whose chosen audio track is not the first (issue #1263) always needs a rendition
    carrying that track, whatever its codecs: a preview for a video, a conversion for audio.
    """
    if audio_stream_index and probe.audio_codec is not None:
        return (
            PlaybackNeed.AUDIO_ONLY_PREVIEW
            if probe.video_codec is not None
            else PlaybackNeed.CONVERT_AUDIO
        )
    if probe.video_codec is not None:
        if _video_plays(probe) or probe.audio_codec is None:
            return PlaybackNeed.NONE
        return PlaybackNeed.AUDIO_ONLY_PREVIEW
    if probe.audio_codec is None or _audio_plays(probe):
        return PlaybackNeed.NONE
    return PlaybackNeed.CONVERT_AUDIO


def media_probe_from_engine(probed: engine_media.ProbedMedia) -> MediaProbe:
    """Build a :class:`MediaProbe` from the engine's probe. Pure.

    Cover art (an MP3, M4A or FLAC picture) is not a video stream in the engine's answer, so
    the file is judged as the audio it is.
    """
    audio = next((s for s in probed.streams if s.kind == "audio"), None)
    video = next((s for s in probed.streams if s.kind == "video"), None)
    return MediaProbe(
        formats=frozenset(
            part.strip().lower() for part in probed.format_name.split(",") if part.strip()
        ),
        audio_codec=audio.codec.lower() if audio and audio.codec else None,
        video_codec=video.codec.lower() if video and video.codec else None,
        major_brand=probed.major_brand,
        channels=audio.channels if audio else None,
        sample_rate=audio.sample_rate if audio else None,
        duration=probed.duration,
    )


def probe_media(presigned_url: str) -> MediaProbe:
    """Probe the original behind ``presigned_url`` in the engine (``MediaService.Probe``).

    Raises:
        RuntimeError: The engine could not probe it (no engine, or the file is unreadable).
    """
    try:
        probed = engine_media.probe(
            engine_media.presigned_source(presigned_url), timeout_s=PROBE_TIMEOUT_SECONDS
        )
    except EngineError as e:
        raise RuntimeError(f"probe failed: {e}") from e
    return media_probe_from_engine(probed)


def rendition_object_name(storage_path: str) -> str:
    """The object key for a file's rendition, next to its original. Pure.

    Derived from the original's full key, not from its directory. URL imports store
    originals as ``media/{user}/{uuid}.ext``, so many files share a directory, while every
    original key is unique.
    """
    return f"{storage_path}{RENDITION_SUFFIX}"


def encode_audio_rendition(
    presigned_url: str,
    output_path: str,
    probe: MediaProbe,
    audio_stream_index: int | None = None,
) -> None:
    """Have the engine encode the rendition of one audio track (``MediaService.Render``) to a file.

    The engine runs v0.7.0's command: AAC, ``-aac_coder fast`` (measured on a 60-minute
    44.1 kHz stereo AIFF: 56 s against 157 s for the default coder at the same bitrate),
    stereo above two channels, 48 kHz above 48 kHz, ``+faststart``.

    Raises:
        RuntimeError: The engine failed, timed out, or wrote nothing.
    """
    timeout = ENCODE_TIMEOUT_FLOOR_SECONDS + int((probe.duration or 0) * 0.25)
    try:
        with open(output_path, "wb") as out:
            written = engine_media.render_rendition(
                engine_media.presigned_source(presigned_url),
                out,
                audio_stream_index=effective_audio_index(audio_stream_index),
                bitrate_kbps=RENDITION_AUDIO_BITRATE_KBPS,
                timeout_s=timeout,
            )
    except EngineError as e:
        raise RuntimeError(f"rendition encode failed: {e}") from e
    if written == 0:
        raise RuntimeError("rendition encode produced no output")


def resolve_playback(
    content_type: str | None, storage_path: str | None, playback_path: str | None
) -> PlaybackSource | None:
    """What the player should load for a file: its rendition if it has one. Pure.

    Returns None when the file has no stored media at all.
    """
    if playback_path:
        is_video = bool(content_type and content_type.lower().startswith("video/"))
        return PlaybackSource(
            object_name=playback_path,
            content_type=RENDITION_CONTENT_TYPE,
            mode=PlaybackMode.AUDIO_ONLY if is_video else PlaybackMode.CONVERTED,
        )
    if not storage_path:
        return None
    return PlaybackSource(
        object_name=storage_path,
        content_type=normalize_media_content_type(content_type) or "application/octet-stream",
        mode=PlaybackMode.ORIGINAL,
    )
