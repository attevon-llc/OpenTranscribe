"""Every FFmpeg component the code names is one the image build enables and verifies.

The source-built FFmpeg (``backend/docker/ffmpeg.sh``) lists, per kind, the encoders, muxers,
filters and protocols the application uses (REQUIRED_*).
Its first version left out libwebp, the only WebP encoder FFmpeg has, while thumbnails are WebP
by default: every thumbnail failed with "Error selecting an encoder", and the build, the test
suite and the scans all passed because a missing thumbnail is logged, not raised. ``ffmpeg.sh verify`` fails the image build when the binary lacks a listed
component; this test keeps the lists complete against the backend code and the engine's ffmpeg
command lines.

Names are the run-time ones (``ffmpeg -encoders`` / ``-muxers`` / ``-filters`` /
``-protocols``).
"""

from __future__ import annotations

import re
import subprocess
from functools import cache
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
FFMPEG_SH = ROOT / "backend" / "docker" / "ffmpeg.sh"
SOURCE_GLOBS = (
    (ROOT / "backend" / "app", "**/*.py"),
    (ROOT / "engine" / "crates", "*/src/**/*.rs"),
)

#: FFmpeg encoder and muxer for each thumbnail format ``app/services/thumbnail.py`` can write
#: (it picks the muxer through a variable, so the format scan below cannot see "mjpeg").
THUMBNAIL_ENCODERS = {"webp": "libwebp", "jpeg": "mjpeg"}
THUMBNAIL_MUXERS = {"webp": "webp", "jpeg": "mjpeg"}

#: Formats the code names with ``-f`` on the INPUT side. Every demuxer is built, so they need no
#: muxer: ``watch_sources/multipart.py`` reads a concat list (``-f concat -i list``).
INPUT_FORMATS = {"concat"}

#: Filters the ffmpeg CLI or libavfilter inserts without the code naming them: fftools/
#: ffmpeg_filter.c (trim/atrim for -t, crop, transpose/hflip/vflip/rotate for a display matrix,
#: format/aformat/scale for the output format, null/anull, apad) and libavfilter/formats.c
#: (scale, aresample and premultiply_dynamic as conversion filters), FFmpeg 9.1.
IMPLICIT_FILTERS = {
    "null", "anull", "format", "aformat", "scale", "aresample", "trim", "atrim", "crop",
    "transpose", "hflip", "vflip", "rotate", "apad", "premultiply_dynamic",
}  # fmt: skip

#: The muxer FFmpeg 9.1 picks for an output extension: av_guess_format takes the first muxer
#: in libavformat/allformats.c order whose ``.p.extensions`` lists it (``.asf`` also matches the
#: earlier ``argo_asf``, a game-audio format; enabling only ``asf`` makes it the one chosen).
EXTENSION_MUXER = {
    ".mp4": "mp4", ".m4v": "ipod", ".mov": "mov", ".f4v": "f4v", ".m4a": "ipod",
    ".m4b": "ipod", ".3gp": "3gp", ".3g2": "3g2", ".webm": "webm", ".mkv": "matroska",
    ".mka": "matroska", ".ogg": "ogg", ".oga": "oga", ".ogv": "ogv", ".opus": "opus",
    ".spx": "spx", ".wav": "wav", ".avi": "avi", ".mp3": "mp3", ".mp2": "mp2", ".mpa": "mp2",
    ".aac": "adts", ".flac": "flac", ".aif": "aiff", ".aiff": "aiff", ".aifc": "aiff",
    ".wma": "asf", ".wmv": "asf", ".asf": "asf", ".ts": "mpegts", ".mts": "mpegts",
    ".m2ts": "mpegts", ".mpg": "mpeg", ".mpeg": "mpeg", ".vob": "vob", ".ac3": "ac3",
    ".eac3": "eac3", ".flv": "flv", ".amr": "amr",
}  # fmt: skip
#: Upload extensions no FFmpeg muxer lists, so even a full build cannot write them by name.
NO_MUXER_EXTENSIONS = {".3ga", ".weba", ".wave", ".mpga", ".awb"}

_ENCODER_ARG = re.compile(
    r'"-(?:c|codec|acodec|vcodec)(?::[avs])?",\s*"(?P<flag>[^"]+)"'
    r'|\b(?:acodec|vcodec)="(?P<kwarg>[^"]+)"'
)
_FORMAT_ARG = re.compile(r'"-f",\s*"(?P<flag>[^"]+)"|\bformat="(?P<kwarg>[a-z0-9_]+)"')
_FILTER_CALL = re.compile(r'\.filter\(\s*"(?P<name>[a-z0-9_]+)"')
_FILTERGRAPH_ARG = re.compile(r'"-(?:vf|af|filter_complex|filter:[av])",\s*"(?P<graph>[^"]+)"')


def _run(*args: str) -> list[str]:
    result = subprocess.run(
        ["bash", str(FFMPEG_SH), *args], capture_output=True, text=True, check=True, timeout=30
    )
    return result.stdout.split()


@cache
def _required(kind: str) -> frozenset[str]:
    return frozenset(_run("required", kind))


@cache
def _ffmpeg_sources() -> tuple[str, ...]:
    """Every backend module and engine source file that mentions ffmpeg or ffprobe."""
    texts = []
    for base, pattern in SOURCE_GLOBS:
        for path in base.glob(pattern):
            text = path.read_text(encoding="utf-8")
            if re.search(r"ffmpeg|ffprobe", text, re.IGNORECASE):
                texts.append(text)
    return tuple(texts)


def _named(pattern: re.Pattern[str], *groups: str) -> set[str]:
    named: set[str] = set()
    for text in _ffmpeg_sources():
        for found in pattern.finditer(text):
            named.update(found.group(g) for g in groups if found.group(g))
    return named


def _filters_named() -> set[str]:
    named = _named(_FILTER_CALL, "name")
    for graph in _named(_FILTERGRAPH_ARG, "graph"):
        for chain in re.split(r"[,;]", graph):
            name = re.sub(r"\[[^]]*\]", "", chain).split("=", 1)[0].strip()
            if name:
                named.add(name)
    return named


def test_the_scans_find_what_they_are_meant_to_find() -> None:
    """Guard the guard: an empty scan would make every comparison below vacuous."""
    assert {"libmp3lame", "pcm_s16le", "pcm_f32le", "libx264", "aac"} <= _named(
        _ENCODER_ARG, "flag", "kwarg"
    )
    assert {"s16le", "f32le", "webp", "concat"} <= _named(_FORMAT_ARG, "flag", "kwarg")
    assert {"fps", "blackframe", "metadata", "thumbnail", "scale"} <= _filters_named()


def test_every_encoder_named_in_the_code_is_required() -> None:
    named = _named(_ENCODER_ARG, "flag", "kwarg") - {"copy"}
    assert not named - _required("encoders"), sorted(named - _required("encoders"))


def test_every_subtitle_encoder_the_video_export_picks_is_required() -> None:
    from app.services.video_subtitle_burn import _get_video_codecs

    encoders = {_get_video_codecs(fmt)[1] for fmt in ("mp4", "mkv", "anything-else")}
    assert encoders <= _required("encoders"), sorted(encoders - _required("encoders"))


def test_every_thumbnail_format_has_its_encoder_and_muxer_required() -> None:
    from app.core.constants import THUMBNAIL_FORMAT

    assert THUMBNAIL_FORMAT in THUMBNAIL_ENCODERS, f"no encoder mapped for {THUMBNAIL_FORMAT}"
    assert set(THUMBNAIL_ENCODERS.values()) <= _required("encoders")
    assert set(THUMBNAIL_MUXERS.values()) <= _required("muxers")


def test_every_output_format_named_in_the_code_is_a_required_muxer() -> None:
    named = _named(_FORMAT_ARG, "flag", "kwarg") - INPUT_FORMATS
    assert not named - _required("muxers"), sorted(named - _required("muxers"))


def _output_extensions() -> set[str]:
    """Extensions the code writes: every upload one (a stitched multipart recording keeps its
    parts' extension), the audio downloads, and the playback rendition."""
    from app.services.audio_extraction import _AUDIO_COPY_CONTAINERS
    from app.services.audio_extraction import _AUDIO_ENCODE_PRESETS
    from app.services.playback_rendition import RENDITION_SUFFIX
    from app.utils.file_validation import _EXTENSION_FAMILIES

    extensions = set(_EXTENSION_FAMILIES)
    extensions |= {f".{ext}" for ext, _ in _AUDIO_COPY_CONTAINERS.values()}
    extensions |= {f".{ext}" for ext, _, _ in _AUDIO_ENCODE_PRESETS.values()}
    extensions.add(Path(RENDITION_SUFFIX).suffix)
    return extensions


def test_every_extension_the_code_writes_has_its_muxer_required() -> None:
    extensions = _output_extensions()
    unmapped = extensions - set(EXTENSION_MUXER) - NO_MUXER_EXTENSIONS
    assert not unmapped, f"map these to the muxer FFmpeg picks: {sorted(unmapped)}"
    muxers = {EXTENSION_MUXER[ext] for ext in extensions if ext in EXTENSION_MUXER}
    assert muxers <= _required("muxers"), sorted(muxers - _required("muxers"))


def test_playback_streaming_muxers_are_required() -> None:
    """The on-demand playback plan writes HLS with fMP4 segments and remuxes to MP4 (#1055)."""
    assert {"hls", "mp4", "mov"} <= _required("muxers")
    assert {"libx264", "aac"} <= _required("encoders")


def test_every_filter_named_or_inserted_is_required() -> None:
    needed = _filters_named() | IMPLICIT_FILTERS
    assert not needed - _required("filters"), sorted(needed - _required("filters"))


def test_verify_checks_every_required_kind_in_the_binary() -> None:
    source = FFMPEG_SH.read_text()
    verify = source[source.index("cmd_verify() {") :]
    verify = verify[: verify.index("\n}\n")]
    for kind in ("encoders", "muxers", "filters", "protocols"):
        assert f"require_built {kind}" in verify, kind
