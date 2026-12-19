"""Every FFmpeg component the code names is one the image build enables and verifies.

The source-built FFmpeg (``backend/docker/ffmpeg.sh``) enables every decoder, demuxer, parser and
bitstream filter, and only the encoders, muxers, filters and protocols on its REQUIRED_* lists.
Its first version left out libwebp, the only WebP encoder FFmpeg has, while thumbnails are WebP
by default: every thumbnail failed with "Error selecting an encoder", and the build, the test
suite and the scans all passed because a missing thumbnail is logged, not raised. Since the build
enables nothing it is not told to, the same failure now waits behind any component the code
starts to name. ``ffmpeg.sh verify`` fails the image build when the binary lacks a listed
component; this test keeps the lists complete against the backend code and the engine's ffmpeg
command lines.

Names are the run-time ones (``ffmpeg -encoders`` / ``-muxers`` / ``-filters`` /
``-protocols``); ffmpeg.sh maps the few whose ``./configure`` name differs.
"""

from __future__ import annotations

import re
import subprocess
from functools import cache
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
FFMPEG_SH = ROOT / "backend" / "docker" / "ffmpeg.sh"
SOURCE_GLOBS = (
    (ROOT / "backend" / "app", "**/*.py"),
    (ROOT / "engine" / "crates", "*/src/**/*.rs"),
)

#: The engine's ffmpeg recipes (L1D-M2): every command line the media child runs is built here.
ENGINE_ARGS = ROOT / "engine" / "crates" / "ot-engine-audio" / "src" / "ffmpeg" / "args.rs"
#: The audio export's copy containers (v0.7.0's ``_AUDIO_COPY_CONTAINERS``, now ``COPY_CONTAINERS``).
ENGINE_MEDIA = ROOT / "engine" / "crates" / "ot-engine-audio" / "src" / "ffmpeg" / "media.rs"

#: Formats the code names with ``-f`` on the INPUT side. Every demuxer is built, so they need no
#: muxer: ``watch_sources/multipart.py`` reads a concat list (``-f concat -i list``).
INPUT_FORMATS = {"concat"}

#: Filters the ffmpeg CLI or libavfilter inserts without the code naming them: fftools/
#: ffmpeg_filter.c (trim/atrim for -t, crop, transpose/hflip/vflip/rotate for a display matrix,
#: format/aformat/scale for the output format, null/anull, apad) and libavfilter/formats.c
#: (scale, aresample and premultiply_dynamic as conversion filters), FFmpeg 9.1.
IMPLICIT_FILTERS = {
    "null",
    "anull",
    "format",
    "aformat",
    "scale",
    "aresample",
    "trim",
    "atrim",
    "crop",
    "transpose",
    "hflip",
    "vflip",
    "rotate",
    "apad",
    "premultiply_dynamic",
}

#: The muxer FFmpeg 9.1 picks for an output extension: av_guess_format takes the first muxer
#: in libavformat/allformats.c order whose ``.p.extensions`` lists it (``.asf`` also matches the
#: earlier ``argo_asf``, a game-audio format; enabling only ``asf`` makes it the one chosen).
EXTENSION_MUXER = {
    ".mp4": "mp4",
    ".m4v": "ipod",
    ".mov": "mov",
    ".f4v": "f4v",
    ".m4a": "ipod",
    ".m4b": "ipod",
    ".3gp": "3gp",
    ".3g2": "3g2",
    ".webm": "webm",
    ".mkv": "matroska",
    ".mka": "matroska",
    ".ogg": "ogg",
    ".oga": "oga",
    ".ogv": "ogv",
    ".opus": "opus",
    ".spx": "spx",
    ".wav": "wav",
    ".avi": "avi",
    ".mp3": "mp3",
    ".mp2": "mp2",
    ".mpa": "mp2",
    ".aac": "adts",
    ".flac": "flac",
    ".aif": "aiff",
    ".aiff": "aiff",
    ".aifc": "aiff",
    ".wma": "asf",
    ".wmv": "asf",
    ".asf": "asf",
    ".ts": "mpegts",
    ".mts": "mpegts",
    ".m2ts": "mpegts",
    ".mpg": "mpeg",
    ".mpeg": "mpeg",
    ".vob": "vob",
    ".ac3": "ac3",
    ".eac3": "eac3",
    ".flv": "flv",
    ".amr": "amr",
}
#: Upload extensions no FFmpeg muxer lists, so even a full build cannot write them by name.
NO_MUXER_EXTENSIONS = {".3ga", ".weba", ".wave", ".mpga", ".awb"}

_ENCODER_ARG = re.compile(
    r'"-(?:c|codec|acodec|vcodec)(?::[avs])?",\s*"(?P<flag>[^"]+)"'
    r'|\b(?:acodec|vcodec)="(?P<kwarg>[^"]+)"'
)
_FORMAT_ARG = re.compile(r'"-f",\s*"(?P<flag>[^"]+)"|\bformat="(?P<kwarg>[a-z0-9_]+)"')
_FILTER_CALL = re.compile(r'\.filter\(\s*"(?P<name>[a-z0-9_]+)"')
_FILTERGRAPH_ARG = re.compile(r'"-(?:vf|af|filter_complex|filter:[av])",\s*"(?P<graph>[^"]+)"')
#: A filter chain the engine builds with ``format!`` (the thumbnail chain, the playback scalers):
#: a string literal of ``name=options`` links.
_RUST_FILTER_CHAIN = re.compile(r'format!\(\s*"(?P<graph>,?[a-z_]+=[^"]*)"')
#: ``name=value`` strings the chain scan matches that are not filter links: ``verify.rs`` asks
#: ``ffmpeg -h decoder=h264`` (a help topic) for the NVDEC check.
NOT_FILTERS = {"decoder"}
#: ``SubtitleTarget::Mp4 => ("mov_text", ".mp4")``: the subtitle mux's codec and container.
_SUBTITLE_TARGET = re.compile(
    r'SubtitleTarget::\w+ => \("(?P<codec>[a-z_]+)", "(?P<suffix>\.[a-z0-9]+)"\)'
)
#: ``("aac", "m4a", "audio/mp4")``: a source codec, the extension it is copied into, the MIME type.
_COPY_CONTAINER = re.compile(r'\("[a-z0-9_]+", "(?P<ext>[a-z0-9]+)", "audio/')


def _run(*args: str) -> list[str]:
    result = subprocess.run(
        ["bash", str(FFMPEG_SH), *args], capture_output=True, text=True, check=True, timeout=30
    )
    return result.stdout.split()


@cache
def _required(kind: str) -> frozenset[str]:
    return frozenset(_run("required", kind))


@cache
def _flags(profile: str) -> tuple[str, ...]:
    return tuple(_run("configure-flags", profile))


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
    for graph in _named(_FILTERGRAPH_ARG, "graph") | _named(_RUST_FILTER_CHAIN, "graph"):
        # Quoted option values ('min(720,ih)') and escaped commas (min(320\\,iw)) are not links.
        graph = re.sub(r"'[^']*'", "", graph)
        for chain in re.split(r"(?<!\\)[,;]", graph):
            name = re.sub(r"\[[^]]*\]", "", chain).split("=", 1)[0].strip()
            if re.fullmatch(r"[a-z0-9_]+", name):
                named.add(name)
    return named - NOT_FILTERS


def test_the_scans_find_what_they_are_meant_to_find() -> None:
    """Guard the guard: an empty scan would make every comparison below vacuous."""
    assert {"libmp3lame", "pcm_s16le", "libx264", "aac", "libwebp"} <= _named(
        _ENCODER_ARG, "flag", "kwarg"
    )
    assert {"s16le", "wav", "ipod", "mp4", "webp", "concat"} <= _named(_FORMAT_ARG, "flag", "kwarg")
    assert {"fps", "blackframe", "metadata", "thumbnail", "scale", "scale_cuda"} <= _filters_named()


def test_every_encoder_named_in_the_code_is_required() -> None:
    named = _named(_ENCODER_ARG, "flag", "kwarg") - {"copy"}
    assert not named - _required("encoders"), sorted(named - _required("encoders"))


def _subtitle_targets() -> dict[str, str]:
    """The subtitle mux's codec for each container suffix it writes (``Recipe::subtitle_mux``)."""
    return {
        m.group("suffix"): m.group("codec")
        for m in _SUBTITLE_TARGET.finditer(ENGINE_ARGS.read_text(encoding="utf-8"))
    }


def test_every_subtitle_codec_and_container_the_subtitle_mux_writes_is_required() -> None:
    targets = _subtitle_targets()
    assert targets == {".mp4": "mov_text", ".mkv": "srt"}, "the scan lost the subtitle targets"
    assert set(targets.values()) <= _required("encoders")
    assert {EXTENSION_MUXER[suffix] for suffix in targets} <= _required("muxers")


def test_every_output_format_named_in_the_code_is_a_required_muxer() -> None:
    named = _named(_FORMAT_ARG, "flag", "kwarg") - INPUT_FORMATS
    assert not named - _required("muxers"), sorted(named - _required("muxers"))


def _output_extensions() -> set[str]:
    """Extensions the engine writes by name: every upload one (a stitched multipart recording
    keeps its parts' extension) and the audio downloads (MP3, WAV, and the copy containers)."""
    from app.utils.file_validation import _EXTENSION_FAMILIES

    copies = {m.group("ext") for m in _COPY_CONTAINER.finditer(ENGINE_MEDIA.read_text("utf-8"))}
    assert {"m4a", "opus", "flac"} <= copies, "the scan lost the audio export's copy containers"
    return set(_EXTENSION_FAMILIES) | {f".{ext}" for ext in copies | {"mp3", "wav"}}


def test_every_extension_the_code_writes_has_its_muxer_required() -> None:
    extensions = _output_extensions()
    unmapped = extensions - set(EXTENSION_MUXER) - NO_MUXER_EXTENSIONS
    assert not unmapped, f"map these to the muxer FFmpeg picks: {sorted(unmapped)}"
    muxers = {EXTENSION_MUXER[ext] for ext in extensions if ext in EXTENSION_MUXER}
    assert muxers <= _required("muxers"), sorted(muxers - _required("muxers"))


def test_playback_streaming_muxers_are_required() -> None:
    """The on-demand playback plan writes HLS with fMP4 segments and remuxes to MP4 (#1055)."""
    assert {"hls", "mp4", "mov"} <= _required("muxers")
    assert {"libx264", "h264_nvenc", "aac"} <= _required("encoders")


#: What the engine's startup check (L1D-M2, ``ot-engine-audio`` ``ffmpeg/verify.rs``
#: ``REQUIRED_ENCODERS`` / ``REQUIRED_MUXERS``) refuses to serve media without: a binary missing
#: one marks the media role unhealthy, so the image build must already have it. ``segment`` is the
#: playback lanes' segment muxer; the subtitle mux writes ``mov_text`` (MP4) and ``srt`` (MKV).
ENGINE_STARTUP_ENCODERS = {
    "pcm_s16le",
    "aac",
    "libwebp",
    "libx264",
    "libmp3lame",
    "mov_text",
    "srt",
    "flac",
}
ENGINE_STARTUP_MUXERS = {
    "s16le",
    "wav",
    "mp4",
    "ipod",
    "mp3",
    "matroska",
    "webp",
    "hls",
    "segment",
    "flac",
}


def test_the_engine_startup_check_finds_everything_it_requires() -> None:
    assert not ENGINE_STARTUP_ENCODERS - _required("encoders"), sorted(
        ENGINE_STARTUP_ENCODERS - _required("encoders")
    )
    assert not ENGINE_STARTUP_MUXERS - _required("muxers"), sorted(
        ENGINE_STARTUP_MUXERS - _required("muxers")
    )


def test_every_filter_named_or_inserted_is_required() -> None:
    needed = _filters_named() | IMPLICIT_FILTERS
    assert not needed - _required("filters"), sorted(needed - _required("filters"))


@pytest.mark.parametrize("profile", ["engine", "backend"])
def test_configure_enables_exactly_the_lists_and_keeps_every_input_component(profile: str) -> None:
    flags = _flags(profile)
    for kind, listed in (
        ("encoder", "encoders"),
        ("muxer", "muxers"),
        ("filter", "filters"),
        ("protocol", f"protocols-{profile}"),
    ):
        assert f"--disable-{kind}s" in flags, kind
        enabled = [f for f in flags if f.startswith(f"--enable-{kind}=")]
        assert len(enabled) == 1, enabled
        assert len(enabled[0].split("=", 1)[1].split(",")) == len(_required(listed)), kind
    narrowed = [f for f in flags if re.match(r"--disable-(decoder|demuxer|parser|bsf)", f)]
    assert not narrowed, f"input coverage must not shrink: {narrowed}"
    assert {"--disable-indevs", "--disable-outdevs", "--disable-ffplay", "--disable-doc"} <= set(
        flags
    )


def test_the_engine_profile_has_no_network_and_no_tls() -> None:
    flags = _flags("engine")
    assert {"--disable-network", "--disable-avdevice"} <= set(flags)
    assert _required("protocols-engine") == {"file", "pipe"}
    assert "--enable-openssl" not in flags


def test_the_backend_profile_reaches_presigned_urls() -> None:
    """The backend's Python media code hands ffmpeg/ffprobe MinIO presigned URLs (thumbnails,
    preprocessing, segment seeks) and PyAV links libavdevice."""
    flags = _flags("backend")
    assert "--enable-openssl" in flags
    assert "--disable-network" not in flags and "--disable-avdevice" not in flags
    assert {"file", "pipe", "http", "https", "tcp", "tls"} <= _required("protocols-backend")


@pytest.mark.parametrize("profile", ["engine", "backend"])
def test_nvenc_is_built_and_nothing_nonfree(profile: str) -> None:
    flags = set(_flags(profile))
    assert {"--enable-ffnvcodec", "--enable-nvenc", "--enable-gpl"} <= flags
    assert "h264_nvenc" in _required("encoders")
    banned = {"--enable-nonfree", "--enable-cuda-nvcc", "--enable-cuda-sdk", "--enable-libnpp"}
    assert not flags & banned, flags & banned


@pytest.mark.parametrize("profile", ["engine", "backend"])
def test_gpu_playback_decodes_and_scales_on_the_card_without_nonfree_tools(profile: str) -> None:
    """Playback is GPU first: NVDEC decode, scale_cuda, NVENC (the engine's playback pipeline).
    The CUDA filters' kernels are compiled by clang (``--enable-cuda-llvm``), never by nvcc."""
    flags = set(_flags(profile))
    assert {"--enable-nvdec", "--enable-cuda-llvm"} <= flags
    assert {"scale_cuda", "hwupload_cuda"} <= _required("filters")
    source = FFMPEG_SH.read_text()
    verify = source[source.index("cmd_verify() {") :]
    assert "-h decoder=h264" in verify, "verify must prove NVDEC is built in"


def test_verify_checks_every_required_kind_in_the_binary() -> None:
    source = FFMPEG_SH.read_text()
    verify = source[source.index("cmd_verify() {") :]
    verify = verify[: verify.index("\n}\n")]
    for kind in ("encoders", "muxers", "filters", "protocols"):
        assert f"require_built {kind}" in verify, kind
