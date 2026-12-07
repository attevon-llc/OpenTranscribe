"""The browser-playback fixture matrix: real ffmpeg-generated files and the route each takes.

Shared by the decision tests and the playback e2e. Every row is generated at test time by the
ffmpeg on ``PATH`` (WebM is remuxed from a committed fixture: the shipped ffmpeg has no VP9
encoder, see ``tests/fixtures/ffmpeg_encoders.py``). Which formats play was measured with
Playwright Firefox and Chromium (issue #1044); a file is ``direct`` only when both played it
with sound (and, for video, with a picture). Rows added for issue #1055 are the "picture plays,
sound does not" combinations and the codecs no browser decodes.

Not generated here: HEVC (no libx265 in the shipped ffmpeg; a committed fixture is the e2e
lane's job, and the decision test builds that probe by hand).
"""

from __future__ import annotations

from tests.fixtures import ffmpeg_encoders as enc

_A = ["-f", "lavfi", "-i", "sine=frequency=440:duration=0.6:sample_rate=44100"]
_V = ["-f", "lavfi", "-i", "testsrc=size=64x48:rate=10:duration=0.6", *_A]
_H264 = ["-c:v", "libx264", "-pix_fmt", "yuv420p"]

DIRECT = "direct"
HLS_COPY = "hls_copy"
HLS_VIDEO = "hls_video"
HLS_AUDIO = "hls_audio"

#: filename -> (ffmpeg output args, declared type, route under ``playback.video_transcode=auto``).
FIXTURES: dict[str, tuple[list[str], str, str]] = {
    # --- plays as uploaded: no session, no cost
    "a.mp3": ([*_A, "-c:a", "libmp3lame"], "audio/mpeg", DIRECT),
    "a.wav": ([*_A, "-c:a", "pcm_s16le"], "audio/wav", DIRECT),
    "a24.wav": ([*_A, "-c:a", "pcm_s24le"], "audio/wav", DIRECT),
    "a.flac": ([*_A, "-c:a", "flac"], "audio/flac", DIRECT),
    "a.ogg": ([*_A, *enc.VORBIS], "audio/ogg", DIRECT),
    "a.opus": ([*_A, *enc.OPUS], "audio/ogg", DIRECT),
    "a.aac": ([*_A, "-c:a", "aac", "-f", "adts"], "audio/aac", DIRECT),
    "a.m4a": ([*_A, "-c:a", "aac"], "audio/mp4", DIRECT),
    "v.mp4": ([*_V, *_H264, "-c:a", "aac"], "video/mp4", DIRECT),
    "v.webm": ([*enc.WEBM_VP9_OPUS], "video/webm", DIRECT),
    "v.mov": ([*_V, *_H264, "-c:a", "aac"], "video/quicktime", DIRECT),
    "v.mkv": ([*_V, *_H264, "-c:a", "aac"], "video/x-matroska", DIRECT),
    # --- audio no browser decodes: the full replacement is an audio-only stream
    "a.aiff": ([*_A, "-c:a", "pcm_s16be"], "audio/x-aiff", HLS_AUDIO),
    "a.wma": ([*_A, "-c:a", "wmav2"], "audio/x-ms-wma", HLS_AUDIO),
    "alac.m4a": ([*_A, "-c:a", "alac"], "audio/mp4", HLS_AUDIO),
    "adpcm.wav": ([*_A, "-c:a", "adpcm_ms"], "audio/wav", HLS_AUDIO),
    "a.ac3": ([*_A, "-c:a", "ac3"], "audio/ac3", HLS_AUDIO),
    "a.mp2": ([*_A, "-c:a", "mp2"], "audio/mpeg", HLS_AUDIO),
    # --- video whose picture no browser shows (or whose container none opens, with a picture they
    # decode): the picture is copied when its codec allows (hls_copy), else transcoded (hls_video)
    "v.avi": ([*_V, "-c:v", "mpeg4", "-c:a", "libmp3lame"], "video/x-msvideo", HLS_VIDEO),
    "v.wmv": ([*_V, "-c:v", "wmv2", "-c:a", "wmav2"], "video/x-ms-wmv", HLS_VIDEO),
    "v.mpg": ([*_V, "-c:v", "mpeg2video", "-c:a", "mp2"], "video/mpeg", HLS_VIDEO),
    "v.ts": ([*_V, *_H264, "-c:a", "aac"], "video/mp2t", HLS_COPY),
    "v.flv": ([*_V, *_H264, "-c:a", "aac"], "video/x-flv", HLS_COPY),
    # MPEG-4 Part 2 inside MP4: both browsers play the sound with a black picture.
    "mpeg4.mp4": ([*_V, "-c:v", "mpeg4", "-c:a", "aac"], "video/mp4", HLS_VIDEO),
    # H.264 in 3GP plays in Chromium; Firefox refuses the container.
    "v.3gp": ([*_V, *_H264, "-c:a", "aac"], "video/3gpp", HLS_COPY),
    "prores.mov": (
        [*_V, "-c:v", "prores_ks", "-c:a", "pcm_s16le"],
        "video/quicktime",
        HLS_VIDEO,
    ),
    # --- picture plays, sound does not: the picture is copied and the sound re-encoded
    "ac3.mkv": ([*_V, *_H264, "-c:a", "ac3"], "video/x-matroska", HLS_COPY),
    "flac.mkv": ([*_V, *_H264, "-c:a", "flac"], "video/x-matroska", HLS_COPY),
    "mp3.mkv": ([*_V, *_H264, "-c:a", "libmp3lame"], "video/x-matroska", HLS_COPY),
    "pcm.mov": ([*_V, *_H264, "-c:a", "pcm_s16le"], "video/quicktime", HLS_COPY),
    "alac.mov": ([*_V, *_H264, "-c:a", "alac"], "video/quicktime", HLS_COPY),
}

#: Needs ``libtheora``, which the shipped ffmpeg may lack; the test skips the row when absent.
OPTIONAL_FIXTURES: dict[str, tuple[str, list[str], str, str]] = {
    "theora.ogv": (
        "libtheora",
        [*_V, "-c:v", "libtheora", *enc.VORBIS],
        "video/ogg",
        HLS_VIDEO,
    ),
}
