"""The backend images ship FFmpeg built from the signed upstream source, never Debian's.

Debian's ffmpeg 7.1 carried CRITICAL CVEs with no Debian fix, and its dependency chain pulled
libxml2 and libtiff (more unfixed CRITICALs) into every backend image; the binary PyAV wheel
added a second, bundled FFmpeg. ``backend/docker/ffmpeg.sh`` is the one home for the version,
checksum, configure flags and runtime packages, and all three backend Dockerfiles build through
it. These are static checks over the files; the build itself runs ``ffmpeg.sh verify``.
"""

from __future__ import annotations

import re
import subprocess
from functools import cache
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

BACKEND = Path(__file__).resolve().parents[2]
SCRIPT = BACKEND / "docker" / "ffmpeg.sh"
DOCKERFILES = ["Dockerfile.prod", "Dockerfile.lite", "Dockerfile.blackwell"]
PYAV_IMAGES = ["Dockerfile.prod", "Dockerfile.blackwell"]


@cache
def _script_text() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def _script_value(name: str) -> str:
    match = re.search(rf'^{name}="([^"]*)"$', _script_text(), re.MULTILINE)
    assert match, f"ffmpeg.sh defines no {name}"
    return match.group(1)


def _script_list(name: str) -> list[str]:
    match = re.search(rf"^{name}=\((.*?)\)", _script_text(), re.MULTILINE | re.DOTALL)
    assert match, f"ffmpeg.sh defines no {name} array"
    body = re.sub(r"#[^\n]*", "", match.group(1))
    return [token.strip('"') for token in body.split()]


def _run(*args: str) -> str:
    return subprocess.run(
        ["bash", str(SCRIPT), *args], capture_output=True, text=True, check=True, timeout=30
    ).stdout


@cache
def _stages(name: str) -> list[list[str]]:
    """Logical instructions (continuations joined, comments dropped), split per stage."""
    text = re.sub(r"\\\n", " ", (BACKEND / name).read_text(encoding="utf-8"))
    stages: list[list[str]] = []
    for line in (ln.strip() for ln in text.splitlines()):
        if not line or line.startswith("#"):
            continue
        if line.upper().startswith("FROM "):
            stages.append([])
        if stages:
            stages[-1].append(line)
    return stages


def _apt_installed_tokens(instructions: list[str]) -> set[str]:
    tokens: set[str] = set()
    for ins in instructions:
        for segment in re.findall(r"apt-get install([^&;|]*)", ins):
            tokens.update(t for t in segment.split() if not t.startswith("-"))
    return tokens


def test_the_script_pins_a_release_its_checksum_and_the_signing_key() -> None:
    assert re.fullmatch(r"\d+\.\d+(\.\d+)?", _script_value("FFMPEG_VERSION"))
    assert re.fullmatch(r"[0-9a-f]{64}", _script_value("FFMPEG_SHA256"))
    assert re.fullmatch(r"[0-9A-F]{40}", _script_value("FFMPEG_SIGNING_KEY_FPR").replace(" ", ""))
    assert "sha256sum -c" in _script_text(), "the build no longer checks the pinned sha256"
    assert _run("version").strip() == _script_value("FFMPEG_VERSION")


def test_the_nvenc_headers_are_pinned_by_checksum_and_commit() -> None:
    """nv-codec-headers publishes no signature: a sha256 and the tag's commit stand in for it."""
    assert re.fullmatch(r"\d+\.\d+\.\d+\.\d+", _script_value("NV_CODEC_HEADERS_VERSION"))
    assert re.fullmatch(r"[0-9a-f]{64}", _script_value("NV_CODEC_HEADERS_SHA256"))
    assert re.fullmatch(r"[0-9a-f]{40}", _script_value("NV_CODEC_HEADERS_COMMIT"))
    assert '"$NV_CODEC_HEADERS_SHA256"' in _script_text(), "the build must check the headers"


def test_the_pinned_release_carries_the_cve_fixes() -> None:
    """9.1 is the first release of the master line with the vf_deband and af_dynaudnorm fixes."""
    version = tuple(int(part) for part in _script_value("FFMPEG_VERSION").split("."))
    assert version >= (9, 1)


def test_help_lists_every_subcommand() -> None:
    usage = _run("--help")
    for command in ("build", "register", "verify", "runtime-packages", "check-signature"):
        assert re.search(rf"^\s+{command}\b", usage, re.MULTILINE), command


@pytest.mark.parametrize("profile", ["engine", "backend"])
def test_configure_names_every_external_library_and_nothing_from_the_cve_chain(
    profile: str,
) -> None:
    flags = _run("configure-flags", profile).split()
    assert "--disable-autodetect" in flags, "a stray -dev header would silently link a library"
    assert {"--enable-libx264", "--enable-libmp3lame", "--enable-libdav1d"} <= set(flags)
    assert ("--enable-openssl" in flags) == (profile == "backend"), "TLS only where URLs are read"
    enabled = {f.removeprefix("--enable-") for f in flags if f.startswith("--enable-")}
    assert not enabled & {"libxml2", "librist", "libbluray", "librsvg", "gnutls"}, enabled


@pytest.mark.parametrize("profile", ["engine", "backend"])
def test_runtime_packages_exclude_the_libraries_that_carried_the_criticals(profile: str) -> None:
    packages = _run("runtime-packages", profile).split()
    assert set(_script_list("COMMON_RUNTIME_PACKAGES")) <= set(packages)
    assert ("libssl3t64" in packages) == (profile == "backend"), packages
    banned = re.compile(r"^(ffmpeg|libav\w*|libsw\w*|libpostproc\w*|libxml2|libtiff\d*|.*curl.*)$")
    assert not [p for p in packages if banned.match(p)], packages


@pytest.mark.parametrize("name", DOCKERFILES)
def test_every_backend_dockerfile_builds_ffmpeg_through_the_script(name: str) -> None:
    stages = _stages(name)
    build_stages = [s for s in stages if any(i.startswith("RUN ot-ffmpeg build") for i in s)]
    assert build_stages, f"{name}: no stage runs `ot-ffmpeg build`"
    assert any("COPY docker/ffmpeg.sh /usr/local/bin/ot-ffmpeg" in i for i in build_stages[0])
    assert "RUN ot-ffmpeg build backend" in build_stages[0], "backend images need the URL protocols"
    assert re.search(r"\bAS ffmpeg-build$", build_stages[0][0]), build_stages[0][0]


@pytest.mark.parametrize("name", DOCKERFILES)
def test_the_runtime_stage_installs_neither_ffmpeg_nor_curl(name: str) -> None:
    final = _stages(name)[-1]
    installed = _apt_installed_tokens(final)
    assert installed, f"{name}: final stage has no apt-get install at all"
    assert not installed & {"ffmpeg", "curl"}, installed
    assert any("ot-ffmpeg install-runtime-packages backend" in i for i in final)
    assert any(re.search(r"\bot-ffmpeg verify backend\b", i) for i in final), (
        f"{name}: the final stage never runs `ot-ffmpeg verify`"
    )


@pytest.mark.parametrize("name", PYAV_IMAGES)
def test_pyav_is_compiled_against_the_built_ffmpeg(name: str) -> None:
    runs = [i for stage in _stages(name) for i in stage if "--no-binary av" in i]
    assert runs, f"{name}: PyAV is installed from the binary wheel (it bundles its own FFmpeg)"
    run = runs[0]
    assert "PKG_CONFIG_PATH=/opt/ffmpeg/lib/pkgconfig" in run
    assert "--no-cache-dir" in run or (
        '--cache-dir "/root/.cache/pip/pyav-ffmpeg-$(ot-ffmpeg version)"' in run
    ), "a cached wheel built against an older FFmpeg could be reused"
    assert "grep -oE '^av==" in run, "the PyAV version must come from the requirements.txt pin"
