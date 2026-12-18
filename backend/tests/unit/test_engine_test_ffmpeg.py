"""The engine's tests run against the pinned FFmpeg's ``test`` profile, which can make fixtures.

The engine's media tests make their input with ``-f lavfi -i sine=...`` and friends. The image's
FFmpeg (the ``engine`` profile of ``backend/docker/ffmpeg.sh``) has no device library at all, so
those tests could pass nowhere (46 failures on every host, none a code defect). The
``test`` profile is the same release and configure flags plus the lavfi device and the few
encoders, muxers and filters a fixture command names (``TEST_FIXTURE_*``). It is never shipped:
the image builds only the ``engine`` profile. These checks keep the extra lists exactly equal to
what the tests name, so an addition to a test is caught here and not as a 234 exit mid-suite.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from functools import cache
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
FFMPEG_SH = ROOT / "backend" / "docker" / "ffmpeg.sh"
DOCKERFILE = ROOT / "engine" / "docker" / "Dockerfile"
HOOK = ROOT / "scripts" / "engine" / "engine-cargo-hook.sh"
ENGINE_WORKFLOW = ROOT / ".github" / "workflows" / "engine.yml"
TEST_SOURCES = tuple(sorted((ROOT / "engine" / "crates").glob("*/tests/**/*.rs")))

#: A lavfi source in a fixture command: the first string literal after `lavfi` ... `-i`, as a
#: filter name before its `=` options (`"sine=f=440"`, `format!("testsrc2={v}")`).
_LAVFI_SOURCE = re.compile(r'"lavfi"[^;]{0,120}?"-i"[^"]{0,40}?"(?P<name>[a-z][a-z0-9]*)=', re.S)
_ENCODER = re.compile(r'"-(?:c|codec)(?::[av])?(?::\d)?",\s*"(?P<name>[a-z0-9_]+)"')
_MUXER = re.compile(r'"-f",\s*"(?P<name>[a-z0-9_]+)"')
_FILTER_GRAPH = re.compile(r'"-(?:af|vf|filter_complex)",\s*"(?P<graph>[^"]+)"')
#: Input-side formats, not muxers.
_INPUT_FORMATS = {"lavfi"}
#: Encoders no test names but ffmpeg picks by itself for a muxer a test does name: `-f null` wraps
#: decoded video frames in wrapped_avframe, `-f rawvideo` writes them with rawvideo.
_ENCODER_OF_MUXER = {"wrapped_avframe": "null", "rawvideo": "rawvideo"}


def _run(*args: str) -> list[str]:
    result = subprocess.run(
        ["bash", str(FFMPEG_SH), *args], capture_output=True, text=True, check=True, timeout=30
    )
    return result.stdout.split()


@cache
def _tests_text() -> str:
    return "\n".join(path.read_text(encoding="utf-8") for path in TEST_SOURCES)


def _named(pattern: re.Pattern[str]) -> set[str]:
    return {m.group("name") for m in pattern.finditer(_tests_text())}


def _graph_filters() -> set[str]:
    names: set[str] = set()
    for graph in (m.group("graph") for m in _FILTER_GRAPH.finditer(_tests_text())):
        for link in re.split(r"[,;]", re.sub(r"\[[^]]*\]", "", graph)):
            name = link.split("=", 1)[0].strip()
            if re.fullmatch(r"[a-z][a-z0-9_]*", name):
                names.add(name)
    return names


def test_the_scans_find_what_they_are_meant_to_find() -> None:
    """Guard the guard: an empty scan would make every comparison below vacuous."""
    assert TEST_SOURCES, "no engine test sources found"
    assert {"sine", "testsrc", "color", "aevalsrc"} <= _named(_LAVFI_SOURCE)
    assert {"libx264", "aac", "flac", "mpeg4"} <= _named(_ENCODER)
    assert {"mp4", "matroska", "null", "md5"} <= _named(_MUXER)
    assert {"pan", "concat", "astats"} <= _graph_filters()


@pytest.mark.parametrize(
    ("kind", "required", "named"),
    [
        ("encoders", "encoders", lambda: _named(_ENCODER) - {"copy"}),
        ("muxers", "muxers", lambda: _named(_MUXER) - _INPUT_FORMATS),
        ("filters", "filters", lambda: _named(_LAVFI_SOURCE) | _graph_filters()),
    ],
)
def test_what_the_tests_name_is_built_and_every_extra_is_named(
    kind: str, required: str, named: Callable[[], set[str]]
) -> None:
    used = named()
    built = set(_run("required", required))
    extra = set(_run("required", f"test-{kind}"))
    assert not used - built - extra, f"the test profile lacks {sorted(used - built - extra)}"
    if kind == "encoders":
        muxers = _named(_MUXER)
        used = used | {enc for enc, mux in _ENCODER_OF_MUXER.items() if mux in muxers}
    assert not extra - used, f"TEST_FIXTURE_{kind.upper()} no test names {sorted(extra - used)}"
    assert not extra & built, f"already required, not an extra: {sorted(extra & built)}"


def test_the_test_profile_is_the_engine_build_plus_lavfi_and_the_fixture_components() -> None:
    engine = _run("configure-flags", "engine")
    test = _run("configure-flags", "test")
    assert "--enable-indev=lavfi" in test
    assert "--enable-avdevice" in test
    dropped = [flag for flag in engine if flag not in test]
    assert dropped == ["--disable-avdevice"], dropped
    assert "--disable-network" in test
    assert "--enable-protocol=file,pipe" in test
    assert not [flag for flag in test if flag.startswith("--enable-openssl")]
    assert "--enable-libx264" in test
    assert "--enable-nvenc" in test, "the GPU playback leg runs the same binary"
    assert _run("runtime-packages", "test") == _run("runtime-packages", "engine")
    assert _run("build-packages", "test") == _run("build-packages", "engine")


def test_the_image_ships_the_engine_profile_never_the_test_one() -> None:
    text = re.sub(r"\\\n", " ", DOCKERFILE.read_text(encoding="utf-8"))
    builds = re.findall(r"ot-ffmpeg build (\w+)", text)
    assert sorted(builds) == ["engine", "test"], builds
    stages = re.split(r"(?m)^FROM ", text)[1:]
    # The shipped images are `runtime` (CUDA) and `runtime-cpu`; both build FROM `runtime-base`,
    # which installs the engine FFmpeg and verifies it, so neither re-verifies or sees the test one.
    base = next(s for s in stages if re.search(r" AS runtime-base$", s.split("\n", 1)[0]))
    assert "ffmpeg-test" not in base
    assert "ot-ffmpeg verify engine" in base
    assert "COPY --from=ffmpeg /opt/ffmpeg/bin" in base
    for name in ("runtime", "runtime-cpu"):
        shipped = next(s for s in stages if re.search(rf" AS {name}$", s.split("\n", 1)[0]))
        assert shipped.startswith("runtime-base AS "), name
        assert "ffmpeg-test" not in shipped, name
    export = next(s for s in stages if "AS ffmpeg-test-export" in s.split("\n", 1)[0])
    assert export.startswith("scratch AS ffmpeg-test-export")
    assert "COPY --from=ffmpeg-test /opt/ffmpeg /" in export


def test_the_test_hook_and_ci_provide_the_pinned_test_ffmpeg() -> None:
    hook = HOOK.read_text(encoding="utf-8")
    run_test = hook[hook.index("run_test() {") : hook.index("doc_leg()")]
    assert "scripts/engine/engine-test-ffmpeg.sh" in run_test
    assert "export OT_ENGINE_TEST_FFMPEG" in run_test
    steps = yaml.safe_load(ENGINE_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["gates"]["steps"]
    names = [step.get("name", "") for step in steps]
    build = next(
        i for i, n in enumerate(names) if "test ffmpeg" in n.lower() and "cache" not in n.lower()
    )
    test = next(i for i, n in enumerate(names) if n.startswith("test"))
    assert build < test, "the pinned test ffmpeg must be built before the test step"
    assert "scripts/engine/engine-test-ffmpeg.sh" in steps[build]["run"]
    caches = [s for s in steps if "test ffmpeg" in s.get("name", "").lower() and "uses" in s]
    assert caches, "CI does not cache the built test ffmpeg"
    assert "hashFiles('backend/docker/ffmpeg.sh')" in caches[0]["with"]["key"]
    assert ".claude/tmp/engine-test-ffmpeg" in caches[0]["with"]["path"]
