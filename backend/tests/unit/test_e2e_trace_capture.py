"""Pins the e2e trace-capture mechanism (``tests/e2e/trace_capture.py``), no browser needed.

Why: release e2e runs lost 1-4 tests to a page that never booted inside a fixture that opens its
own ``browser.new_context(...)``; pytest-playwright's ``--tracing`` only covers its own
``context`` fixture, so those failures left no trace. The recorder wraps ``browser.new_context``
once. These tests prove it keeps the zip for a failed test, deletes it for a passed one, honours
``--tracing``, leaves pytest-playwright's own contexts alone, and that the conftest still wires
it (and nothing launches a browser around it).
"""

from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

E2E_DIR = Path(__file__).resolve().parents[1] / "e2e"


def _load_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "trace_capture_under_test", E2E_DIR / "trace_capture.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


tc = _load_module()


class _FakeTracing:
    def __init__(self) -> None:
        self.started: dict[str, bool] | None = None
        self.stops = 0

    def start(self, **kwargs: bool) -> None:
        self.started = kwargs

    def stop(self, path: str) -> None:
        self.stops += 1
        Path(path).write_bytes(b"PK-fake-trace")


class _FakeContext:
    def __init__(self) -> None:
        self.tracing = _FakeTracing()
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _FakeBrowser:
    def new_context(self, **_kwargs: Any) -> _FakeContext:
        return _FakeContext()


def _recorder(tmp_path: Path, mode: str = "retain-on-failure") -> tuple[Any, _FakeBrowser]:
    rec = tc.TraceRecorder(tmp_path, mode)
    browser = _FakeBrowser()
    rec.install(browser)
    return rec, browser


def _run_item(
    rec: Any, browser: _FakeBrowser, *, failed: bool, nodeid: str = "tests/e2e/test_x.py::test_a"
) -> tuple[_FakeContext, list[Path]]:
    rec.begin_item(nodeid)
    ctx = browser.new_context(viewport=None)
    ctx.close()
    rec.record_report(failed)
    return ctx, rec.end_item()


def test_failed_test_keeps_trace_under_output_dir_named_per_node(tmp_path: Path) -> None:
    rec, browser = _recorder(tmp_path)
    ctx, kept = _run_item(rec, browser, failed=True)
    assert ctx.tracing.started == {"screenshots": True, "snapshots": True, "sources": True}
    assert ctx.closed
    expected = tmp_path / tc.folder_name_for("tests/e2e/test_x.py::test_a") / "custom-trace-1.zip"
    assert kept == [expected]
    assert expected.read_bytes() == b"PK-fake-trace"


def test_passed_test_deletes_trace(tmp_path: Path) -> None:
    rec, browser = _recorder(tmp_path)
    ctx, kept = _run_item(rec, browser, failed=False)
    assert ctx.tracing.stops == 1
    assert kept == []
    assert list(tmp_path.rglob("*.zip")) == []


def test_failure_in_setup_report_counts(tmp_path: Path) -> None:
    rec, browser = _recorder(tmp_path)
    rec.begin_item("n::t")
    browser.new_context().close()
    rec.record_report(True)  # setup failed
    rec.record_report(False)  # teardown passed afterwards
    assert len(rec.end_item()) == 1


def test_context_left_open_is_finalised_at_item_end(tmp_path: Path) -> None:
    rec, browser = _recorder(tmp_path)
    rec.begin_item("n::t")
    ctx = browser.new_context()
    rec.record_report(True)
    assert len(rec.end_item()) == 1
    assert ctx.tracing.stops == 1
    ctx.close()  # a late close must not stop twice
    assert ctx.tracing.stops == 1


def test_mode_on_keeps_passing_and_off_installs_nothing(tmp_path: Path) -> None:
    rec, browser = _recorder(tmp_path, "on")
    _, kept = _run_item(rec, browser, failed=False)
    assert len(kept) == 1
    rec_off, browser_off = _recorder(tmp_path / "off", "off")
    rec_off.begin_item("n::t")
    assert browser_off.new_context().tracing.started is None


def test_contexts_made_by_pytest_playwright_are_not_double_traced(tmp_path: Path) -> None:
    rec, browser = _recorder(tmp_path)
    rec.begin_item("n::t")
    # Run the call from a frame whose module name is the plugin's.
    namespace: dict[str, Any] = {"__name__": tc._PLUGIN_MODULE}
    exec("def make(browser):\n    return browser.new_context()\n", namespace)  # noqa: S102 - fixed literal, simulates the plugin's frame
    assert namespace["make"](browser).tracing.started is None


def test_folder_name_matches_plugin_formula() -> None:
    from slugify import slugify

    assert tc.folder_name_for("a/b.py::t[x]") == slugify("a/b.py::t[x]")
    assert tc.folder_name_for("a::t", 3) == slugify("a::t") + "-retry2"


def _e2e_sources() -> dict[str, ast.Module]:
    return {p.name: ast.parse(p.read_text()) for p in sorted(E2E_DIR.glob("*.py"))}


def test_conftest_registers_the_plugin_that_wires_recorder() -> None:
    conftest = (E2E_DIR / "conftest.py").read_text()
    assert "TraceCapturePlugin()" in conftest and "pluginmanager.register" in conftest
    plugin = ast.parse((E2E_DIR / "trace_capture.py").read_text())
    cls = next(
        n for n in plugin.body if isinstance(n, ast.ClassDef) and n.name == "TraceCapturePlugin"
    )
    methods = {n.name: ast.unparse(n) for n in cls.body if isinstance(n, ast.FunctionDef)}
    assert "TRACE_RECORDER.install(browser)" in methods["browser"]
    assert "TRACE_RECORDER.begin_item" in methods["pytest_runtest_setup"]
    assert "TRACE_RECORDER.end_item" in methods["pytest_runtest_makereport"]
    assert "screenshot_on_failure" not in conftest or "rep_call" in conftest  # reader still present


def test_nothing_launches_a_browser_around_the_traced_fixture() -> None:
    """A second `chromium.launch()` would yield contexts the wrapper never sees."""
    offenders = []
    for name, tree in _e2e_sources().items():
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "launch"
            ):
                offenders.append(f"{name}:{node.lineno}")
    # styling_ab.py is a standalone CLI (own sync_playwright), not run under pytest.
    assert [o for o in offenders if not o.startswith("styling_ab.py:")] == []


def test_guard_detects_launch_calls() -> None:
    tree = ast.parse("pw.chromium.launch()")
    assert any(
        isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "launch" for n in ast.walk(tree)
    )


@pytest.mark.parametrize(
    ("mode", "expected"), [("on", True), ("retain-on-failure", True), ("off", False)]
)
def test_modes_enabled(mode: str, expected: bool, tmp_path: Path) -> None:
    assert tc.TraceRecorder(tmp_path, mode).enabled is expected
