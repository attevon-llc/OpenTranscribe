"""Thumbnail frame choice: seek point, ffmpeg filter graph, and a real black-slate clip."""

import shutil
import subprocess
from unittest.mock import patch

import pytest

from app.core import constants
from app.services import thumbnail as thumb


@pytest.mark.parametrize(
    ("duration", "expected"),
    [
        (None, 1.0),
        (0, 1.0),
        (-5, 1.0),
        (0.8, 0.4),  # never past the end
        (1.5, 0.75),
        (10, 1.0),
        (100, 5.0),
        (3600, constants.THUMBNAIL_MAX_SEEK_SECONDS),
    ],
)
def test_seek_is_clamped(duration, expected):
    assert thumb.thumbnail_seek_seconds(duration) == pytest.approx(expected)


def test_url_command_has_thumbnail_filter_and_computed_seek():
    captured: dict[str, list[str]] = {}

    def capture(self, *a, **k):
        captured["args"] = self.compile()
        return b"webp", b""

    import ffmpeg

    with patch.object(ffmpeg.nodes.OutputStream, "run", capture, create=True):
        out = thumb.generate_thumbnail_from_url("http://x/v.mp4", duration=200)
    assert out == b"webp"
    args = captured["args"]
    assert args[args.index("-ss") + 1] == "10.0"
    assert args.index("-ss") < args.index("-i")
    graph = args[args.index("-filter_complex") + 1] if "-filter_complex" in args else " ".join(args)
    assert "thumbnail=n=" in graph
    assert "blackframe" in graph


def test_url_unknown_duration_seeks_default():
    import ffmpeg

    captured: dict[str, list[str]] = {}

    def capture(self, *a, **k):
        captured["args"] = self.compile()
        return b"webp", b""

    with patch.object(ffmpeg.nodes.OutputStream, "run", capture, create=True):
        thumb.generate_thumbnail_from_url("http://x/v.mp4")
    args = captured["args"]
    assert args[args.index("-ss") + 1] == "1.0"


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_black_slate_clip_yields_coloured_thumbnail(tmp_path):
    clip = tmp_path / "slate.mp4"
    # 6 s of black, then 24 s of solid red.
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=black:s=320x240:r=25:d=6",
            "-f", "lavfi", "-i", "color=c=red:s=320x240:r=25:d=24",
            "-filter_complex", "[0][1]concat=n=2:v=1:a=0",
            "-pix_fmt", "yuv420p", str(clip),
        ],
        check=True,
        timeout=60,
    )  # fmt: skip
    out_png = tmp_path / "thumb.png"
    result = thumb.generate_thumbnail(clip, output_path=out_png.with_suffix(".webp"), duration=30)
    assert result
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(result), str(out_png)], check=True, timeout=30
    )
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(out_png), "-vf", "scale=1:1", "-f", "rawvideo",
         "-pix_fmt", "rgb24", "-"],
        check=True, capture_output=True, timeout=30,
    ).stdout  # fmt: skip
    assert raw[0] > 100, f"expected a red frame, got rgb={tuple(raw)}"
