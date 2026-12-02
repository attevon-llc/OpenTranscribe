"""Every encoder the application asks FFmpeg for is one the image build requires.

The source-built FFmpeg (``backend/docker/ffmpeg.sh``) enables only the external libraries it
names. Its first version left out libwebp, the only WebP encoder FFmpeg has, while thumbnails
are WebP by default: every thumbnail failed with "Error selecting an encoder", and the build,
the test suite and the scans all passed because a missing thumbnail is logged, not raised. The
demo seeder was what caught it. ``ffmpeg.sh verify`` now fails the image build when an entry of
REQUIRED_ENCODERS is missing; this test keeps that list complete against the code.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
FFMPEG_SH = ROOT / "backend" / "docker" / "ffmpeg.sh"
APP = ROOT / "backend" / "app"

#: FFmpeg encoder for each thumbnail format ``app/services/thumbnail.py`` can write.
THUMBNAIL_ENCODERS = {"webp": "libwebp", "jpeg": "mjpeg"}

_CODEC_ARG = re.compile(
    r'"-(?:c|codec):[av]",\s*"(?P<flag>[^"]+)"|(?:acodec|vcodec)="(?P<kwarg>[^"]+)"'
)


def _required_encoders() -> set[str]:
    match = re.search(r"^REQUIRED_ENCODERS=\(([^)]*)\)", FFMPEG_SH.read_text(), re.M)
    assert match is not None, "ffmpeg.sh no longer declares REQUIRED_ENCODERS"
    return set(match.group(1).split())


def _encoders_named_in_code() -> set[str]:
    named: set[str] = set()
    for path in APP.rglob("*.py"):
        for found in _CODEC_ARG.finditer(path.read_text(encoding="utf-8")):
            named.add(found.group("flag") or found.group("kwarg"))
    named.discard("copy")
    return named


def test_the_scan_finds_the_encoders_it_is_meant_to_find():
    """Guard the guard: an empty scan would make the comparison below vacuous."""
    assert {"libmp3lame", "pcm_s16le", "libx264", "aac"} <= _encoders_named_in_code()


def test_every_encoder_named_in_the_code_is_required_by_the_build():
    missing = _encoders_named_in_code() - _required_encoders()
    assert not missing, f"the image build does not require {sorted(missing)}"


def test_every_thumbnail_format_has_its_encoder_required():
    from app.core.constants import THUMBNAIL_FORMAT

    assert THUMBNAIL_FORMAT in THUMBNAIL_ENCODERS, f"no encoder mapped for {THUMBNAIL_FORMAT}"
    assert set(THUMBNAIL_ENCODERS.values()) <= _required_encoders()


def test_verify_checks_the_required_encoders():
    source = FFMPEG_SH.read_text()
    verify = source[source.index("cmd_verify() {") :]
    verify = verify[: verify.index("\n}\n")]
    assert '"${REQUIRED_ENCODERS[@]}"' in verify and "-encoders" in verify
