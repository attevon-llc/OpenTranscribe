"""``tests/fixtures/lavfi_ffmpeg.py``: the ffmpeg fixtures with a synthesised input run on.

The gate image's ffmpeg has no ``lavfi`` device (84 setup errors in one module). The helper
finds the engine's test build through ``OT_ENGINE_TEST_FFMPEG``, gives the child its ``lib/``,
and refuses, with the way out, when nothing with the device exists.
"""

from __future__ import annotations

import os
import shlex
import stat
import subprocess
from pathlib import Path

import pytest

from tests.fixtures.lavfi_ffmpeg import ENV_VAR
from tests.fixtures.lavfi_ffmpeg import lavfi_ffmpeg

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
SHIM = REPO_ROOT / "scripts" / "test" / "gate-container-python.sh"


def _script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def test_the_named_build_is_used_with_its_lib_on_the_childs_library_path(tmp_path, monkeypatch):
    binary = _script(tmp_path / "key" / "bin" / "ffmpeg", "exit 0\n")
    (tmp_path / "key" / "lib").mkdir()
    monkeypatch.setenv(ENV_VAR, str(binary))
    monkeypatch.setenv("LD_LIBRARY_PATH", "/already/there")

    path, env = lavfi_ffmpeg()

    assert path == str(binary)
    assert env["LD_LIBRARY_PATH"] == f"{tmp_path / 'key' / 'lib'}{os.pathsep}/already/there"
    assert os.environ["LD_LIBRARY_PATH"] == "/already/there"


def test_a_named_path_that_is_not_a_file_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV_VAR, str(tmp_path / "missing" / "bin" / "ffmpeg"))

    with pytest.raises(RuntimeError, match="is not a file"):
        lavfi_ffmpeg()


def test_an_ffmpeg_on_path_without_the_device_is_refused_with_the_way_out(tmp_path, monkeypatch):
    _script(tmp_path / "bin" / "ffmpeg", "echo ' D  v4l2  Video4Linux2 output device'\n")
    monkeypatch.delenv(ENV_VAR, raising=False)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:/usr/bin:/bin")

    with pytest.raises(RuntimeError, match="engine-test-ffmpeg.sh"):
        lavfi_ffmpeg()


def test_an_ffmpeg_on_path_with_the_device_is_used(tmp_path, monkeypatch):
    _script(tmp_path / "bin" / "ffmpeg", "echo ' D  lavfi  Libavfilter virtual input device'\n")
    monkeypatch.delenv(ENV_VAR, raising=False)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:/usr/bin:/bin")

    path, _env = lavfi_ffmpeg()

    assert path == str(tmp_path / "bin" / "ffmpeg")


def test_the_container_mounts_the_test_ffmpeg_tree_read_only(tmp_path):
    binary = _script(tmp_path / "elsewhere" / "key" / "bin" / "ffmpeg", "exit 0\n")
    cache = tmp_path / "models"
    cache.mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "OT_GC_IMAGE": "img:test",
        "OT_GC_ROOT": str(REPO_ROOT),
        "OT_GC_MODEL_CACHE_DIR": str(cache),
        ENV_VAR: str(binary),
    }
    proc = subprocess.run(
        [str(SHIM), "--dry-run", "-m", "pytest", "tests/unit", "-q"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 4, proc.stderr
    words = shlex.split(proc.stdout.strip())
    tree = binary.parent.parent
    assert f"type=bind,src={tree},dst={tree},readonly" in words
    assert ENV_VAR in {words[i + 1] for i, w in enumerate(words) if w == "-e"}
    assert "LD_LIBRARY_PATH" not in {words[i + 1] for i, w in enumerate(words) if w == "-e"}
