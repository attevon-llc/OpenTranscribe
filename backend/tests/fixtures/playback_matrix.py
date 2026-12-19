"""The playback format matrix: one real file per upload format, generated with the PINNED ffmpeg.

The rows are the #1044/#1054/#1055 matrix (measured in Playwright Chromium and Firefox) plus the
"picture plays, sound does not" combinations. Each row records the route the server must pick
(the media playback design notes), so the same table drives the decision
test, the e2e playback test (``tests/e2e/test_media_playback_formats.py``) and the load test.

Content: video rows are re-encodes of the committed 5 s speech clip ``media/sample_short.mp4``
(real picture, real voice), audio rows of ``media/sample_short.wav``, so every upload goes through
the real pipeline and ends with a transcript, and "picture" and "sound" are checkable.

Which ffmpeg: never the host's distro build. :func:`pinned_ffmpeg` resolves ``PLAYBACK_FFMPEG_DIR``,
else the host's pinned static build ``/opt/ffmpeg-9.1`` (a ``bin/`` directory; a ``lib/`` is
optional and put on ``LD_LIBRARY_PATH`` only when present). Authoring the matrix needs a build
with the wide encoder set (mpeg4, ac3, alac, mp2 ...); the 9.1 minimal build the backend image
ships (``/opt/ffmpeg``) only has what the app uses, and :func:`generate_matrix` says which
encoders a build lacks instead of failing inside ffmpeg. Inside the backend image the shipped
build is the ``ffmpeg`` on ``PATH``: pass ``Ffmpeg.on_path()``. That build has no libtheora, libx265
or libvpx, so those three rows are committed files (``media/README.md`` says how they were made).

Command line: ``python3 playback_matrix.py --out DIR [--rows a.mp3 v.avi ...] [--list]``.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path
from typing import Literal

Route = Literal["direct", "hls_copy", "hls_video", "hls_audio"]

MEDIA_DIR = Path(__file__).resolve().parent / "media"
SPEECH_VIDEO = MEDIA_DIR / "sample_short.mp4"
SPEECH_AUDIO = MEDIA_DIR / "sample_short.wav"
# The host's pinned wide-encoder build (BtbN GPL static, bin/ only). Not the backend image's
# minimal 9.1, which keeps only the 11 encoders the app ships (no mpeg4, wmv2, prores, mp2, ac3 ...)
# that this matrix needs to AUTHOR files; decoding is complete in both.
_PINNED_DIRS = ("/opt/ffmpeg-9.1",)

#: Segments are 6 s (plan section 3.4): a 60 s file has 10, enough to seek across.
SEEK_ROW = "seek_long.avi"
SEEK_LOOPS = 11  # 5 s x 12 = 60 s
#: A 10 minute file for the load test: 100 segments, long enough for 1x pace plus seeks.
LOAD_ROW = "load_long.avi"
LOAD_LOOPS = 119  # 5 s x 120 = 600 s


class PinnedFfmpegMissingError(RuntimeError):
    """The pinned ffmpeg is not installed; the host's distro build must not stand in for it."""


@dataclass(frozen=True)
class Ffmpeg:
    """An ffmpeg/ffprobe pair and the environment it needs."""

    ffmpeg: Path
    ffprobe: Path
    env: dict[str, str]

    @classmethod
    def from_dir(cls, directory: Path) -> Ffmpeg:
        env = dict(os.environ)
        libs = [str(directory / "lib")] if (directory / "lib").is_dir() else []
        env["LD_LIBRARY_PATH"] = ":".join(
            part for part in (*libs, env.get("LD_LIBRARY_PATH", "")) if part
        )
        return cls(directory / "bin" / "ffmpeg", directory / "bin" / "ffprobe", env)

    @classmethod
    def on_path(cls) -> Ffmpeg:
        """The ``ffmpeg`` on ``PATH``: the pinned build inside the backend image only."""
        ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
        if ffmpeg is None or ffprobe is None:
            raise PinnedFfmpegMissingError("no ffmpeg/ffprobe on PATH")
        return cls(Path(ffmpeg), Path(ffprobe), dict(os.environ))

    def encoders(self) -> set[str]:
        """The encoder names this build was compiled with."""
        out = subprocess.run(
            [str(self.ffmpeg), "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
            env=self.env,
        ).stdout
        names: set[str] = set()
        for line in out.splitlines():
            fields = line.split()
            if len(fields) >= 2 and len(fields[0]) == 6 and fields[0][0] in "VAS":
                names.add(fields[1])
        return names


def pinned_ffmpeg() -> Ffmpeg:
    """The pinned wide-encoder build: ``PLAYBACK_FFMPEG_DIR``, else ``/opt/ffmpeg-9.1``."""
    candidates = [os.environ["PLAYBACK_FFMPEG_DIR"]] if "PLAYBACK_FFMPEG_DIR" in os.environ else []
    candidates += _PINNED_DIRS
    for candidate in candidates:
        directory = Path(candidate)
        if (directory / "bin" / "ffmpeg").is_file():
            return Ffmpeg.from_dir(directory)
    raise PinnedFfmpegMissingError(
        "the pinned ffmpeg is not installed; set PLAYBACK_FFMPEG_DIR to a directory holding bin/ffmpeg "
        "and bin/ffprobe of a build with the wide encoder set (the host's pinned /opt/ffmpeg-9.1; "
        f"not the backend image's minimal /opt/ffmpeg). Tried: {', '.join(candidates)}"
    )


@dataclass(frozen=True)
class Row:
    """One upload format.

    Attributes:
        name: file name, with the extension the upload keeps.
        mime: the type the upload declares.
        route: the route the server must choose from the probe (plan section 1.1).
        vcodec: expected video codec per ffprobe, ``None`` for audio files.
        acodec: expected audio codec per ffprobe.
        args: ffmpeg output arguments; empty for a committed file.
        committed: file under ``media/`` for a row no pinned encoder can make.
        chromium_demotes: the file plays direct elsewhere but Linux Chromium's client check
            (``canPlayType``) sends it to an HLS session (HEVC).
        input: ``video`` rows read the speech clip, ``audio`` rows the speech WAV.
        loops: extra loops of the input (``-stream_loop``), for the long rows.
    """

    name: str
    mime: str
    route: Route
    vcodec: str | None
    acodec: str
    args: tuple[str, ...] = ()
    committed: str | None = None
    chromium_demotes: bool = False
    loops: int = 0
    tags: frozenset[str] = field(default_factory=frozenset)

    @property
    def has_picture(self) -> bool:
        return self.vcodec is not None


_H264 = ("-c:v", "libx264", "-pix_fmt", "yuv420p")
_AAC = ("-c:a", "aac")


def _a(name: str, mime: str, route: Route, acodec: str, *args: str) -> Row:
    return Row(name, mime, route, None, acodec, tuple(args))


def _v(name: str, mime: str, route: Route, vcodec: str, acodec: str, *args: str, **kw) -> Row:
    return Row(name, mime, route, vcodec, acodec, tuple(args), **kw)


ROWS: tuple[Row, ...] = (
    # --- audio that plays as uploaded
    _a("a.mp3", "audio/mpeg", "direct", "mp3", "-c:a", "libmp3lame"),
    _a("a.wav", "audio/wav", "direct", "pcm_s16le", "-c:a", "pcm_s16le"),
    _a("a24.wav", "audio/wav", "direct", "pcm_s24le", "-c:a", "pcm_s24le"),
    _a("a.flac", "audio/flac", "direct", "flac", "-c:a", "flac"),
    _a("a.ogg", "audio/ogg", "direct", "vorbis", "-ac", "2", "-c:a", "vorbis", "-strict", "-2"),
    _a("a.opus", "audio/ogg", "direct", "opus", "-c:a", "opus", "-strict", "-2", "-ar", "48000"),
    _a("a.aac", "audio/aac", "direct", "aac", "-c:a", "aac", "-f", "adts"),
    _a("a.m4a", "audio/mp4", "direct", "aac", "-c:a", "aac"),
    # --- audio no browser decodes: audio-only HLS (route 4)
    _a("a.aiff", "audio/x-aiff", "hls_audio", "pcm_s16be", "-c:a", "pcm_s16be"),
    _a("a.wma", "audio/x-ms-wma", "hls_audio", "wmav2", "-c:a", "wmav2"),
    _a("alac.m4a", "audio/mp4", "hls_audio", "alac", "-c:a", "alac"),
    _a("adpcm.wav", "audio/wav", "hls_audio", "adpcm_ms", "-c:a", "adpcm_ms"),
    _a("a.ac3", "audio/ac3", "hls_audio", "ac3", "-c:a", "ac3", "-ar", "48000"),
    _a("a.mp2", "audio/mpeg", "hls_audio", "mp2", "-c:a", "mp2"),
    # --- video that plays as uploaded
    _v("v.mp4", "video/mp4", "direct", "h264", "aac", *_H264, *_AAC),
    _v("v.mov", "video/quicktime", "direct", "h264", "aac", *_H264, *_AAC),
    _v("v.mkv", "video/x-matroska", "direct", "h264", "aac", *_H264, *_AAC),
    Row("v.webm", "video/webm", "direct", "vp9", "opus", committed="vp9_opus.webm"),
    # HEVC: Firefox on Linux plays it; Chromium without a hardware decoder does not, so the
    # client check (canPlayType) demotes it to an HLS session.
    Row(
        "hevc.mp4",
        "video/mp4",
        "direct",
        "hevc",
        "aac",
        committed="hevc_aac.mp4",
        chromium_demotes=True,
    ),
    # --- video whose picture no browser shows: H.264/AAC HLS transcode (route 3); an H.264 picture in
    # a container no browser opens is copied (route 2, hls_copy), its sound re-encoded
    _v(
        "v.avi",
        "video/x-msvideo",
        "hls_video",
        "mpeg4",
        "mp3",
        "-c:v",
        "mpeg4",
        "-c:a",
        "libmp3lame",
    ),
    _v("h264.avi", "video/x-msvideo", "hls_copy", "h264", "aac", *_H264, *_AAC),
    _v("v.wmv", "video/x-ms-wmv", "hls_video", "wmv2", "wmav2", "-c:v", "wmv2", "-c:a", "wmav2"),
    _v(
        "v.mpg", "video/mpeg", "hls_video", "mpeg2video", "mp2", "-c:v", "mpeg2video", "-c:a", "mp2"
    ),
    _v("v.ts", "video/mp2t", "hls_copy", "h264", "aac", *_H264, *_AAC),
    _v("v.flv", "video/x-flv", "hls_copy", "h264", "aac", *_H264, *_AAC),
    _v("v.3gp", "video/3gpp", "hls_copy", "h264", "aac", *_H264, *_AAC),
    _v("mpeg4.mp4", "video/mp4", "hls_video", "mpeg4", "aac", "-c:v", "mpeg4", *_AAC),
    _v("mpeg4.mkv", "video/x-matroska", "hls_video", "mpeg4", "aac", "-c:v", "mpeg4", *_AAC),
    _v(
        "prores.mov",
        "video/quicktime",
        "hls_video",
        "prores",
        "pcm_s16le",
        "-c:v",
        "prores_ks",
        "-profile:v",
        "0",
        "-c:a",
        "pcm_s16le",
    ),
    Row("theora.ogv", "video/ogg", "hls_video", "theora", "vorbis", committed="theora_vorbis.ogv"),
    # --- the picture plays but one browser plays no sound (#1055): HLS with the picture copied and
    # the sound re-encoded (route 2), so it all plays
    _v(
        "ac3.mkv",
        "video/x-matroska",
        "hls_copy",
        "h264",
        "ac3",
        *_H264,
        "-c:a",
        "ac3",
        "-ar",
        "48000",
    ),
    _v("flac.mkv", "video/x-matroska", "hls_copy", "h264", "flac", *_H264, "-c:a", "flac"),
    _v("mp3.mkv", "video/x-matroska", "hls_copy", "h264", "mp3", *_H264, "-c:a", "libmp3lame"),
    _v("pcm.mov", "video/quicktime", "hls_copy", "h264", "pcm_s16le", *_H264, "-c:a", "pcm_s16le"),
    _v("alac.mov", "video/quicktime", "hls_copy", "h264", "alac", *_H264, "-c:a", "alac"),
    # --- long files: seek across segments, and the load test
    _v(
        SEEK_ROW,
        "video/x-msvideo",
        "hls_video",
        "mpeg4",
        "mp3",
        "-c:v",
        "mpeg4",
        "-c:a",
        "libmp3lame",
        loops=SEEK_LOOPS,
        tags=frozenset({"seek"}),
    ),
    _v(
        LOAD_ROW,
        "video/x-msvideo",
        "hls_video",
        "mpeg4",
        "mp3",
        "-c:v",
        "mpeg4",
        "-c:a",
        "libmp3lame",
        loops=LOAD_LOOPS,
        tags=frozenset({"load"}),
    ),
)

BY_NAME: dict[str, Row] = {row.name: row for row in ROWS}
assert len(BY_NAME) == len(ROWS), "duplicate matrix row name"

#: Rows every browser run covers (the long ones are generated on request).
FORMAT_ROWS: tuple[Row, ...] = tuple(r for r in ROWS if not r.tags)


def generate(row: Row, out_dir: Path, ffmpeg: Ffmpeg) -> Path:
    """Write ``row`` into ``out_dir`` (or copy its committed file) and return the path."""
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / row.name
    if row.committed is not None:
        shutil.copyfile(MEDIA_DIR / row.committed, out)
        return out
    source = SPEECH_VIDEO if row.has_picture else SPEECH_AUDIO
    loop = ["-stream_loop", str(row.loops)] if row.loops else []
    command = [
        str(ffmpeg.ffmpeg),
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        *loop,
        "-i",
        str(source),
        *row.args,
        "-map_metadata",
        "-1",
        str(out),
    ]
    subprocess.run(command, check=True, timeout=300, env=ffmpeg.env)
    return out


def required_encoders(rows: tuple[Row, ...]) -> set[str]:
    """The ``-c:v`` / ``-c:a`` encoders the rows to be generated ask ffmpeg for."""
    needed: set[str] = set()
    for row in rows:
        if row.committed:
            continue
        for flag, value in zip(row.args, row.args[1:], strict=False):
            if flag in ("-c:v", "-c:a"):
                needed.add(value)
    return needed


def generate_matrix(
    out_dir: Path, ffmpeg: Ffmpeg | None = None, rows: tuple[Row, ...] = FORMAT_ROWS
) -> dict[str, Path]:
    """Generate ``rows`` (every format row by default) with the pinned ffmpeg."""
    tool = ffmpeg or pinned_ffmpeg()
    missing = required_encoders(rows) - tool.encoders()
    if missing:
        raise PinnedFfmpegMissingError(
            f"{tool.ffmpeg} lacks the encoders {sorted(missing)}; point PLAYBACK_FFMPEG_DIR at a "
            "build with the wide encoder set (the host's pinned /opt/ffmpeg-9.1)"
        )
    return {row.name: generate(row, out_dir, tool) for row in rows}


def probe_codecs(path: Path, ffmpeg: Ffmpeg) -> tuple[str | None, str | None]:
    """``(video codec, audio codec)`` of the first stream of each kind, per ffprobe."""
    found: dict[str, str] = {}
    for kind in ("v", "a"):
        result = subprocess.run(
            [
                str(ffmpeg.ffprobe),
                "-v",
                "error",
                "-select_streams",
                f"{kind}:0",
                "-show_entries",
                "stream=codec_name",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
            env=ffmpeg.env,
        )
        if result.stdout.strip():
            found[kind] = result.stdout.strip().splitlines()[0]
    return found.get("v"), found.get("a")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, help="directory to write the files into")
    parser.add_argument("--rows", nargs="*", help="row names (default: every format row)")
    parser.add_argument("--list", action="store_true", help="print the rows and their routes")
    options = parser.parse_args(argv)
    if options.list or options.out is None:
        for row in ROWS:
            print(f"{row.name}\t{row.route}\t{row.vcodec or '-'}\t{row.acodec}")
        return 0
    chosen = tuple(BY_NAME[name] for name in options.rows) if options.rows else FORMAT_ROWS
    for name, path in generate_matrix(options.out, rows=chosen).items():
        print(f"{name}\t{path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
