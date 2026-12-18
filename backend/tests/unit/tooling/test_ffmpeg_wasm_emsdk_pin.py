"""The FFmpeg.wasm core is built from ONE emsdk pin, in ``frontend/Dockerfile.prod``.

The core used to be built by two Dockerfiles: ``frontend/Dockerfile.prod`` (what ships) and a
standalone ``frontend/ffmpeg-wasm-build/Dockerfile`` (dev ``prebuild`` and CI). They drifted
(emsdk 6.0.13 vs 3.1.40), so dev and CI tested a different toolchain than the one shipped.
Since CTR-3 the standalone file is gone and ``ffmpeg-wasm-build/build.sh`` exports the core
from Dockerfile.prod's ``ffmpeg-wasm-export`` target. This keeps it that way: exactly one
``emsdk-base`` stage under ``frontend/``.
"""

from __future__ import annotations

import re
from pathlib import Path

_FRONTEND = Path(__file__).resolve().parents[4] / "frontend"
_FROM = re.compile(
    r"^FROM\s+(?:--platform=\S+\s+)?emscripten/emsdk:(\S+)\s+AS\s+emsdk-base\s*$", re.MULTILINE
)


def emsdk_pins(text: str) -> list[str]:
    return _FROM.findall(text)


def test_emsdk_pin_detector_finds_a_pin_and_ignores_other_images() -> None:
    assert emsdk_pins("FROM emscripten/emsdk:6.0.13 AS emsdk-base\n") == ["6.0.13"]
    assert emsdk_pins("FROM --platform=$BUILDPLATFORM emscripten/emsdk:6 AS emsdk-base\n") == ["6"]
    assert emsdk_pins("FROM node:22 AS emsdk-base\n") == []


def test_one_dockerfile_builds_the_core_from_one_emsdk_pin() -> None:
    builders = {
        str(path.relative_to(_FRONTEND)): pins
        for path in sorted(_FRONTEND.rglob("Dockerfile*"))
        if "node_modules" not in path.parts and path.suffix != ".dockerignore"
        if (pins := emsdk_pins(path.read_text(encoding="utf-8")))
    }
    assert list(builders) == ["Dockerfile.prod"], builders
    assert len(builders["Dockerfile.prod"]) == 1, builders
