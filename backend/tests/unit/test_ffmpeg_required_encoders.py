"""Every encoder the application asks FFmpeg for is one the image build requires.

The source-built FFmpeg (``backend/docker/ffmpeg.sh``) enables only the external libraries it
names. Its first version left out libwebp, the only WebP encoder FFmpeg has, while thumbnails
are WebP by default: every thumbnail failed with "Error selecting an encoder", and the build,
the test suite and the scans all passed because a missing thumbnail is logged, not raised. The
demo seeder was what caught it. ``ffmpeg.sh verify`` now fails the image build when an entry of
REQUIRED_ENCODERS is missing; this test keeps that list complete against the code.

Every ffmpeg command line is the engine's since v0.8.0 (DR-4), so the code scanned here is its
recipe file (``ot-engine-audio/src/ffmpeg/args.rs``). Thumbnails are drawn by the engine: its startup check
(``ot-engine-audio/src/ffmpeg/verify.rs``, ``REQUIRED_ENCODERS``) refuses an ffmpeg without
libwebp, so this file no longer maps thumbnail formats.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
FFMPEG_SH = ROOT / "backend" / "docker" / "ffmpeg.sh"
ARGS_RS = ROOT / "engine" / "crates" / "ot-engine-audio" / "src" / "ffmpeg" / "args.rs"

_CODEC_ARG = re.compile(r'"-(?:c|codec):[av]",\s*"(?P<flag>[^"]+)"')


def _required_encoders() -> set[str]:
    match = re.search(r"^REQUIRED_ENCODERS=\(([^)]*)\)", FFMPEG_SH.read_text(), re.M)
    assert match is not None, "ffmpeg.sh no longer declares REQUIRED_ENCODERS"
    return set(match.group(1).split())


def _encoders_named_in_code() -> set[str]:
    named: set[str] = set()
    for found in _CODEC_ARG.finditer(ARGS_RS.read_text(encoding="utf-8")):
        named.add(found.group("flag"))
    named.discard("copy")
    return named


def test_the_scan_finds_the_encoders_it_is_meant_to_find():
    """Guard the guard: an empty scan would make the comparison below vacuous."""
    assert {"libmp3lame", "pcm_s16le", "libx264", "aac", "libwebp"} <= _encoders_named_in_code()


def test_every_encoder_named_in_the_code_is_required_by_the_build():
    missing = _encoders_named_in_code() - _required_encoders()
    assert not missing, f"the image build does not require {sorted(missing)}"


def test_verify_checks_the_required_encoders():
    source = FFMPEG_SH.read_text()
    verify = source[source.index("cmd_verify() {") :]
    verify = verify[: verify.index("\n}\n")]
    assert '"${REQUIRED_ENCODERS[@]}"' in verify and "-encoders" in verify
