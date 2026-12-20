"""The docs-screenshots manifest reader and capture-group.sh wrapper.

capture.py captures one requirement group from shots.toml; capture-group.sh runs the group's
setup script before it and the same script with --undo after it, even when the capture fails.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[4]
SCRIPTS = REPO / ".claude" / "skills" / "docs-screenshots" / "scripts"


def _load_manifest() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ds_manifest", SCRIPTS / "manifest.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["ds_manifest"] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.unit
def test_select_groups_and_unknown_ids() -> None:
    manifest = _load_manifest()
    shots = [manifest.Shot("a", "a.png"), manifest.Shot("b", "b.png", requires="llm")]
    assert list(manifest.select(shots, set(), set())) == ["none", "llm"]
    assert list(manifest.select(shots, set(), {"llm"})) == ["llm"]
    with pytest.raises(ValueError):
        manifest.select(shots, {"zz"}, set())


@pytest.mark.unit
def test_unknown_requires_in_the_manifest_is_rejected(tmp_path: Path) -> None:
    manifest = _load_manifest()
    toml = tmp_path / "shots.toml"
    toml.write_text('[[shot]]\nid = "a"\nfile = "a.png"\nrequires = "bogus"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="unknown requires"):
        manifest.load_manifest(toml)


def _run_group(tmp_path: Path, group: str, capture_exit: int) -> tuple[int, list[str]]:
    setup = tmp_path / "setup"
    setup.mkdir()
    log = tmp_path / "log"
    for name in ("mock-llm.sh", "watch.sh", "mic.sh", "grafana.sh", "share.sh"):
        script = setup / name
        script.write_text(f'#!/bin/bash\necho "setup {name} $*" >> "{log}"\n', encoding="utf-8")
        script.chmod(0o755)
    fake_py = tmp_path / "py"
    fake_py.write_text(
        f'#!/bin/bash\necho "capture $*" >> "{log}"\nexit {capture_exit}\n', encoding="utf-8"
    )
    fake_py.chmod(0o755)
    wrapper = tmp_path / "capture-group.sh"
    shutil.copy(SCRIPTS / "capture-group.sh", wrapper)
    env = {
        **os.environ,
        "DOCS_SETUP_DIR": str(setup),
        "DOCS_PYTHON": str(fake_py),
        "DOCS_MANIFEST": str(tmp_path / "shots.toml"),
    }
    # The fake interpreter ignores capture.py, which only has to be named.
    proc = subprocess.run(
        ["bash", str(wrapper), group, "--seed-bundle", "B", "--commit", "C"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return proc.returncode, lines


@pytest.mark.unit
def test_setup_runs_before_capture_and_undo_after(tmp_path: Path) -> None:
    code, lines = _run_group(tmp_path, "llm", 0)
    assert code == 0
    assert [ln.split()[0] for ln in lines] == ["setup", "capture", "setup"]
    assert lines[0].split()[1] == "mock-llm.sh"
    assert "--undo" in lines[2]
    assert "--requires llm" in lines[1]


@pytest.mark.unit
def test_undo_runs_after_a_failing_capture(tmp_path: Path) -> None:
    code, lines = _run_group(tmp_path, "mic", 3)
    assert code == 3
    assert lines[-1].split()[:3] == ["setup", "mic.sh", "--undo"]


@pytest.mark.unit
def test_group_none_runs_capture_only(tmp_path: Path) -> None:
    code, lines = _run_group(tmp_path, "none", 0)
    assert code == 0
    assert [ln.split()[0] for ln in lines] == ["capture"]


@pytest.mark.unit
def test_unknown_group_exits_2_without_running_anything(tmp_path: Path) -> None:
    code, lines = _run_group(tmp_path, "bogus", 0)
    assert code == 2
    assert lines == []


def _load_capture(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """capture.py does ``import manifest``: other suites import a different top-level ``manifest``
    (scripts/bench/live_goldens), so bind the name to this skill's module for the test only."""
    monkeypatch.syspath_prepend(str(SCRIPTS))
    monkeypatch.setitem(sys.modules, "manifest", _load_manifest())
    spec = importlib.util.spec_from_file_location("ds_capture", SCRIPTS / "capture.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "ds_capture", module)
    spec.loader.exec_module(module)
    return module


def _fake_playwright(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict[str, object]]:
    import io

    from PIL import Image

    seen: dict[str, dict[str, object]] = {"launch": {}, "context": {}}
    buf = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buf, "PNG")

    class Page:
        def __getattr__(self, name: str) -> object:
            return lambda *a, **k: buf.getvalue() if name == "screenshot" else Page()

    class Context:
        def __getattr__(self, name: str) -> object:
            return lambda *a, **k: Page()

    class Browser:
        def new_context(self, **kw: object) -> Context:
            seen["context"] = kw
            return Context()

        def close(self) -> None:
            return None

    class Chromium:
        def launch(self, **kw: object) -> Browser:
            seen["launch"] = kw
            return Browser()

    class Pw:
        chromium = Chromium()

        def __enter__(self) -> Pw:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    import types

    module = types.SimpleNamespace(sync_playwright=lambda: Pw())
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", module)
    return seen


def _capture_args(group: str) -> object:
    import argparse

    return argparse.Namespace(
        viewport=(100, 100),
        theme="dark",
        crop=None,
        path="/",
        no_login=True,
        headed=False,
        max_kb=200,
        shot_requires=group,
    )


@pytest.mark.unit
def test_mic_group_launches_chromium_with_the_fake_media_switches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capture_mod = _load_capture(monkeypatch)
    state = tmp_path / ".claude" / "tmp" / "docs-screenshots" / "otfresh-t1"
    state.mkdir(parents=True)
    (state / "mic.env").write_text(
        "DOCS_CHROMIUM_ARGS='--use-fake-ui-for-media-stream "
        "--use-fake-device-for-media-stream --use-file-for-fake-audio-capture=/x/a.wav'\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(capture_mod, "REPO_ROOT", tmp_path)
    monkeypatch.setenv("DOCS_FRESH_NAME", "t1")
    monkeypatch.setenv("APP_URL", "http://localhost:1")
    seen = _fake_playwright(monkeypatch)
    capture_mod.capture(_capture_args("mic"), [], tmp_path / "o.png")
    assert seen["launch"]["args"] == [
        "--use-fake-ui-for-media-stream",
        "--use-fake-device-for-media-stream",
        "--use-file-for-fake-audio-capture=/x/a.wav",
    ]
    assert seen["context"]["storage_state"] is None


@pytest.mark.unit
def test_grafana_group_loads_the_storage_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capture_mod = _load_capture(monkeypatch)
    state = tmp_path / ".claude" / "tmp" / "docs-screenshots" / "otfresh-docs"
    state.mkdir(parents=True)
    (state / "grafana-state.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(capture_mod, "REPO_ROOT", tmp_path)
    monkeypatch.delenv("DOCS_FRESH_NAME", raising=False)
    monkeypatch.setenv("APP_URL", "http://localhost:1")
    seen = _fake_playwright(monkeypatch)
    capture_mod.capture(_capture_args("grafana"), [], tmp_path / "o.png")
    assert seen["context"]["storage_state"] == state / "grafana-state.json"
    assert seen["launch"]["args"] == []


@pytest.mark.unit
def test_a_group_without_its_setup_output_fails_visibly(tmp_path: Path) -> None:
    manifest = _load_manifest()
    with pytest.raises(FileNotFoundError):
        manifest.launch_options("grafana", "none-here", tmp_path)
    assert manifest.launch_options("llm", "docs", tmp_path) == ([], None)
