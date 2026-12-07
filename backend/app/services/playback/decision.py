"""How a media file plays in a browser: the route decision, from measured tables.

Every upload format is accepted and transcribed, but some originals do not play in Firefox or
Chromium (issue #1044's matrix, extended by issue #1055). The server decides, once per file at
preprocess, which of four routes plays it, and stores the answer as
``media_file.playback_profile`` (``docs/design/v080_media_playback_plan.md`` section 1):

* ``direct``: the original plays as uploaded (presigned URL, as always).
* ``hls_copy``: an on-demand HLS stream by the engine that keeps the original's picture packets
  (H.264, HEVC, VP9, AV1) and re-encodes only the sound to AAC. It is the answer when the picture
  decodes in a browser and only the container or the sound does not.
* ``hls_video``: an on-demand HLS transcode (H.264 / AAC) by the engine.
* ``hls_audio``: an on-demand HLS audio-only stream by the engine.

The playability tables below were measured with Playwright Firefox and Chromium against real
ffmpeg-generated files. An entry is "playable" only when both browsers played it with sound
(and, for video, with a picture). Anything not listed is routed to HLS. That is the safe
direction: an unneeded session still plays, while a missing one leaves the player stuck at 00:00.

The client can only DEMOTE a ``direct`` file (its own ``canPlayType`` check of ``mime``), never
promote one, so :func:`classify` is the one server-side rule set.
"""

from __future__ import annotations

import enum
import json
import subprocess
from dataclasses import dataclass
from typing import Any
from typing import Literal

PROBE_TIMEOUT_SECONDS = 120

#: Version of the stored profile document; bump when a key changes meaning.
PROFILE_VERSION = 1

VideoTranscode = Literal["auto", "off"]


class PlaybackRoute(enum.StrEnum):
    """How a file reaches the player."""

    DIRECT = "direct"
    HLS_COPY = "hls_copy"
    HLS_VIDEO = "hls_video"
    HLS_AUDIO = "hls_audio"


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
#: and hardware-backed Chrome play it, and a transcode would take the picture's quality
#: away from them. Playwright's Chromium build has no HEVC, so Linux Chromium users
#: without hardware decode get an HLS session through the client's ``canPlayType`` check
#: of ``mime`` (plan section 1.2).
_PLAYABLE_VIDEO_CODECS = frozenset({"h264", "vp8", "vp9", "av1", "hevc"})

#: Video codecs the engine can copy into fragmented MP4 for HLS (VP8 has no MP4 sample entry).
#: A browser that cannot decode one asks for a transcode instead (``client_codec``).
_COPYABLE_VIDEO_CODECS = frozenset({"h264", "vp9", "av1", "hevc"})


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
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    video_profile: str | None = None
    video_level: int | None = None
    pix_fmt: str | None = None
    audio_profile: str | None = None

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


def classify(
    probe: MediaProbe,
    audio_stream_index: int | None = None,
    video_transcode: VideoTranscode = "auto",
) -> PlaybackRoute:
    """Decide how a probed original plays in both browsers. Pure.

    A file with a real video stream is judged on its picture and its sound. When both play it
    is ``direct``. Otherwise, when its picture codec is one the engine can copy (H.264, HEVC, VP9,
    AV1) it is ``hls_copy``: the picture packets are kept and only the sound is re-encoded, which
    covers a container no browser opens (AVI, TS, FLV, 3GP) and a picture that plays with sound
    that does not (AC-3 in MKV, PCM or ALAC in MOV, FLAC in MKV). Any other picture is
    ``hls_video`` (picture and sound re-encoded). With ``video_transcode = "off"`` nothing is
    re-encoded for video: such a picture plays as ``hls_audio`` (its sound only).

    A file with no video stream (cover art does not count) is judged as audio, whatever its
    declared type says: ``direct`` when its codec plays, ``hls_audio`` otherwise.

    A browser plays a container's default audio track and offers no way to pick another, so a
    file whose chosen audio track is not the first (issue #1263) always leaves ``direct``,
    whatever its codecs.
    """
    has_audio = probe.audio_codec is not None
    non_first_track = bool(audio_stream_index) and has_audio

    if probe.video_codec is not None:
        picture_ok = _video_plays(probe)
        sound_ok = not has_audio or _audio_plays(probe)
        if picture_ok and sound_ok and not non_first_track:
            return PlaybackRoute.DIRECT
        if probe.video_codec in _COPYABLE_VIDEO_CODECS:
            return PlaybackRoute.HLS_COPY
        if video_transcode == "off":
            if has_audio and (not picture_ok or non_first_track):
                return PlaybackRoute.HLS_AUDIO
            return PlaybackRoute.DIRECT
        return PlaybackRoute.HLS_VIDEO

    if not has_audio:
        return PlaybackRoute.DIRECT
    if non_first_track or not _audio_plays(probe):
        return PlaybackRoute.HLS_AUDIO
    return PlaybackRoute.DIRECT


# --- RFC 6381 type string, for the client's canPlayType check ---------------------------------

_H264_PROFILE_IDC = {
    "baseline": 0x42,
    "constrained baseline": 0x42,
    "main": 0x4D,
    "extended": 0x58,
    "high": 0x64,
    "high 10": 0x6E,
    "high 4:2:2": 0x7A,
    "high 4:4:4 predictive": 0xF4,
}

#: ``profile_compatibility`` byte: constraint_set0 and 1 for Constrained Baseline, else none.
_H264_CONSTRAINED_BASELINE = 0xC0

#: HEVC general_profile_idc and the matching compatibility-flags hex (RFC 6381 / ISO 14496-15).
_HEVC_PROFILES = {"main": (1, "6"), "main 10": (2, "4")}

_AAC_OBJECT_TYPE = {"lc": "40.2", "he-aac": "40.5", "he-aacv2": "40.29"}


def _bit_depth(pix_fmt: str | None) -> int:
    if pix_fmt and "12" in pix_fmt:
        return 12
    if pix_fmt and "10" in pix_fmt:
        return 10
    return 8


def _video_codec_string(probe: MediaProbe) -> str | None:
    codec = probe.video_codec
    profile = (probe.video_profile or "").lower()
    if codec == "h264":
        idc = _H264_PROFILE_IDC.get(profile)
        if idc is None or probe.video_level is None:
            return None
        constraint = _H264_CONSTRAINED_BASELINE if profile == "constrained baseline" else 0
        return f"avc1.{idc:02X}{constraint:02X}{probe.video_level:02X}"
    if codec == "hevc":
        known = _HEVC_PROFILES.get(profile)
        if known is None or probe.video_level is None:
            return None
        return f"hvc1.{known[0]}.{known[1]}.L{probe.video_level}.B0"
    if codec == "vp9":
        return f"vp09.00.10.{_bit_depth(probe.pix_fmt):02d}"
    if codec == "vp8":
        return "vp8"
    if codec == "av1":
        return f"av01.0.08M.{_bit_depth(probe.pix_fmt):02d}"
    return None


def _audio_codec_string(probe: MediaProbe, family: str) -> str | None:
    codec = probe.audio_codec
    if codec == "aac":
        object_type = _AAC_OBJECT_TYPE.get((probe.audio_profile or "lc").lower())
        return f"mp4a.{object_type}" if object_type else None
    if codec == "mp3":
        return "mp4a.6B" if family == _ISO_BMFF else "mp3"
    if codec in {"opus", "vorbis", "flac"}:
        return codec
    return None


def _container_mime(probe: MediaProbe, family: str) -> str | None:
    video = probe.video_codec is not None
    if family == _ISO_BMFF:
        return "video/mp4" if video else "audio/mp4"
    if family == _MATROSKA:
        webm = probe.video_codec in {"vp8", "vp9", "av1"} and probe.audio_codec in {
            None,
            "opus",
            "vorbis",
        }
        if not video:
            return "audio/webm" if webm else "audio/x-matroska"
        return "video/webm" if webm else "video/x-matroska"
    return {
        "mp3": "audio/mpeg",
        "aac": "audio/aac",
        "flac": "audio/flac",
        "ogg": "audio/ogg",
        "wav": "audio/wav",
    }.get(family)


def codecs_mime(probe: MediaProbe) -> str | None:
    """An RFC 6381 type such as ``video/mp4; codecs="hvc1.1.6.L120.B0, mp4a.40.2"``. Pure.

    The player asks ``canPlayType`` of it before using a ``direct`` source. ``None`` when the
    container or a codec cannot be named exactly: the client then trusts the server's route.
    Bare audio containers (MP3, WAV, ...) carry no ``codecs`` parameter.
    """
    family = probe.family
    if family is None:
        return None
    container = _container_mime(probe, family)
    if container is None:
        return None
    parts: list[str] = []
    if probe.video_codec is not None:
        video = _video_codec_string(probe)
        if video is None:
            return None
        parts.append(video)
    if probe.audio_codec is not None and family in {_ISO_BMFF, _MATROSKA}:
        audio = _audio_codec_string(probe, family)
        if audio is None:
            return None
        parts.append(audio)
    if not parts:
        return container
    return f'{container}; codecs="{", ".join(parts)}"'


#: The AAC-LC the engine always writes for a copy rendition's sound (RFC 6381).
_COPY_AUDIO_CODEC = "mp4a.40.2"


def copy_mime(probe: MediaProbe) -> str | None:
    """The type of what an ``hls_copy`` session streams: the original's picture, AAC sound, in MP4.

    The client asks ``MediaSource.isTypeSupported`` of it before loading the session, because the
    picture is not re-encoded: a browser without that decoder needs the transcode instead.
    ``None`` when the picture's codec string cannot be built exactly (the client then trusts the
    server). Pure.
    """
    if probe.video_codec not in _COPYABLE_VIDEO_CODECS:
        return None
    video = _video_codec_string(probe)
    if video is None:
        return None
    parts = [video, _COPY_AUDIO_CODEC] if probe.audio_codec else [video]
    return f'video/mp4; codecs="{", ".join(parts)}"'


def build_profile(probe: MediaProbe, audio_stream_index: int | None = None) -> dict[str, Any]:
    """The ``media_file.playback_profile`` document for a probed original. Pure.

    ``route`` is the decision under ``playback.video_transcode = auto``; ``route_no_video`` is
    the decision under ``off``, stored beside it so flipping the admin setting changes how
    existing files play without a re-probe.
    """
    return {
        "v": PROFILE_VERSION,
        "route": classify(probe, audio_stream_index, "auto").value,
        "route_no_video": classify(probe, audio_stream_index, "off").value,
        "mime": codecs_mime(probe),
        "copy_mime": copy_mime(probe),
        "family": probe.family,
        "vcodec": probe.video_codec,
        "acodec": probe.audio_codec,
        "width": probe.width,
        "height": probe.height,
        "fps": probe.fps,
        "duration": probe.duration,
        "audio_stream_index": audio_stream_index,
    }


def effective_route(
    profile: dict[str, Any] | None, video_transcode: VideoTranscode
) -> PlaybackRoute:
    """The route a stored profile plays by under the current admin setting.

    A NULL profile (a row from before the backfill) plays ``direct``, which is what it did before
    this document existed; the client's media-error fallback covers the files that need more.
    """
    if not profile:
        return PlaybackRoute.DIRECT
    key = "route_no_video" if video_transcode == "off" else "route"
    try:
        return PlaybackRoute(profile.get(key) or profile["route"])
    except (KeyError, ValueError):
        return PlaybackRoute.DIRECT


# --- ffprobe ----------------------------------------------------------------------------------


def _int_or_none(value: object) -> int | None:
    if not isinstance(value, int | float | str):
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _float_or_none(value: object) -> float | None:
    if not isinstance(value, int | float | str):
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _frame_rate(value: object) -> float | None:
    """Read ffprobe's ``"30000/1001"`` as a float; ``"0/0"`` (unknown) is None."""
    if not isinstance(value, str) or "/" not in value:
        return _float_or_none(value)
    num, _, den = value.partition("/")
    try:
        denominator = float(den)
        return round(float(num) / denominator, 3) if denominator else None
    except ValueError:
        return None


def _lower(value: object) -> str | None:
    return str(value).lower() if value else None


def parse_ffprobe(data: dict) -> MediaProbe:
    """Build a :class:`MediaProbe` from ``ffprobe -show_format -show_streams`` JSON. Pure.

    An attached picture (the cover art in an MP3, M4A or FLAC) is a video stream as far as
    ffprobe is concerned. It is skipped, so the file is judged as the audio it is.
    """
    fmt = data.get("format") or {}
    formats = frozenset(
        part.strip().lower() for part in str(fmt.get("format_name") or "").split(",") if part
    )
    audio = None
    video = None
    for stream in data.get("streams") or []:
        kind = stream.get("codec_type")
        if kind == "audio" and audio is None:
            audio = stream
        elif kind == "video" and video is None:
            if (stream.get("disposition") or {}).get("attached_pic"):
                continue
            video = stream
    tags = {str(k).lower(): v for k, v in (fmt.get("tags") or {}).items()}
    return MediaProbe(
        formats=formats,
        audio_codec=(
            str(audio["codec_name"]).lower() if audio and audio.get("codec_name") else None
        ),
        video_codec=(
            str(video["codec_name"]).lower() if video and video.get("codec_name") else None
        ),
        major_brand=str(tags["major_brand"]) if tags.get("major_brand") else None,
        channels=_int_or_none(audio.get("channels")) if audio else None,
        sample_rate=_int_or_none(audio.get("sample_rate")) if audio else None,
        duration=_float_or_none(fmt.get("duration")),
        width=_int_or_none(video.get("width")) if video else None,
        height=_int_or_none(video.get("height")) if video else None,
        fps=_frame_rate(video.get("avg_frame_rate")) if video else None,
        video_profile=str(video["profile"]) if video and video.get("profile") else None,
        video_level=_int_or_none(video.get("level")) if video else None,
        pix_fmt=_lower(video.get("pix_fmt")) if video else None,
        audio_profile=str(audio["profile"]) if audio and audio.get("profile") else None,
    )


def probe_media(source: str) -> MediaProbe:
    """Run ffprobe on a local path or URL.

    Raises:
        RuntimeError: ffprobe failed or timed out.
    """
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        source,
    ]
    try:
        result = subprocess.run(  # noqa: S603 - fixed argv, no shell  # nosec B603
            cmd, capture_output=True, timeout=PROBE_TIMEOUT_SECONDS, check=False
        )
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("ffprobe timed out") from e
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {result.stderr.decode(errors='replace')[:500]}")
    return parse_ffprobe(json.loads(result.stdout or b"{}"))
