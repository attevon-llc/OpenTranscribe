"""Playwright traces for every browser context the e2e suite opens, kept only on failure.

pytest-playwright's ``--tracing`` option only covers contexts made by its own ``context`` /
``page`` fixtures. Most e2e fixtures and tests call ``browser.new_context(...)`` themselves, so
a page that never booted inside one of them (known issue A16: a Vite module-load stall during
fixture setup) left no trace. ``TraceRecorder.install`` wraps ``browser.new_context`` once, so
every such context is traced without touching the call sites.

Mirrors pytest-playwright's own rules (``pytest_playwright.py``): ``--tracing off|on|
retain-on-failure``; the same ``tracing.start(screenshots, snapshots, sources)`` arguments; the
per-test folder is ``<--output>/<slugify(nodeid)>`` (``-retryN`` on a rerun); a test counts as
failed when its setup, call or teardown report failed. Docs:
https://playwright.dev/python/docs/api/class-tracing

Traces land at ``<--output>/<test folder>/custom-trace-<N>.zip``; open one with
``playwright show-trace <zip>``.
"""

from __future__ import annotations

import sys
import warnings
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path
from typing import Any

import pytest
from slugify import slugify

# Contexts pytest-playwright creates itself (via browser.new_context) are already traced by its
# own recorder; starting a second trace on them raises.
_PLUGIN_MODULE = "pytest_playwright.pytest_playwright"
_MAX_NAME = 256


def folder_name_for(nodeid: str, execution_count: int = 1) -> str:
    """Folder name pytest-playwright's ``output_path`` fixture uses for a test."""
    name: str = slugify(nodeid)
    if execution_count > 1:
        name += f"-retry{execution_count - 1}"
    if len(name) < _MAX_NAME:
        return name
    import hashlib

    return f"{name[:100]}-{hashlib.sha256(name.encode()).hexdigest()[:7]}-{name[-100:]}"


@dataclass
class _ItemState:
    folder_name: str
    open_contexts: list[Any] = field(default_factory=list)
    traces: list[Path] = field(default_factory=list)
    failed: bool = False
    counter: int = 0


class TraceRecorder:
    def __init__(self, output_dir: str | Path = "test-results", mode: str = "off") -> None:
        self._output_dir = Path(output_dir).absolute()
        self._mode = mode
        self._state: _ItemState | None = None

    def configure(self, output_dir: str | Path, mode: str) -> None:
        self._output_dir = Path(output_dir).absolute()
        self._mode = mode

    @property
    def enabled(self) -> bool:
        return self._mode in ("on", "retain-on-failure")

    def begin_item(self, nodeid: str, execution_count: int = 1) -> None:
        self._state = _ItemState(folder_name=folder_name_for(nodeid, execution_count))

    def record_report(self, failed: bool) -> None:
        if self._state is not None and failed:
            self._state.failed = True

    def end_item(self) -> list[Path]:
        """Finalise the test's traces: keep them if it failed (or mode is ``on``), else delete."""
        state, self._state = self._state, None
        if state is None:
            return []
        for context in list(state.open_contexts):
            self._stop(state, context)
        keep = self._mode == "on" or (state.failed and self._mode == "retain-on-failure")
        if keep:
            return state.traces
        for trace in state.traces:
            trace.unlink(missing_ok=True)
        return []

    def install(self, browser: Any) -> None:
        """Wrap ``browser.new_context`` so each context made by test code is traced."""
        if not self.enabled:
            return
        original = browser.new_context

        def traced_new_context(*args: Any, **kwargs: Any) -> Any:
            context = original(*args, **kwargs)
            if sys._getframe(1).f_globals.get("__name__") != _PLUGIN_MODULE:
                self._attach(context)
            return context

        browser.new_context = traced_new_context

    def _attach(self, context: Any) -> None:
        state = self._state
        if state is None:
            return
        try:
            context.tracing.start(screenshots=True, snapshots=True, sources=True)
        except Exception as exc:
            warnings.warn(f"e2e trace capture: tracing.start failed: {exc}", stacklevel=3)
            return
        state.open_contexts.append(context)
        original_close = context.close

        def close_and_stop(*args: Any, **kwargs: Any) -> Any:
            self._stop(state, context)
            return original_close(*args, **kwargs)

        context.close = close_and_stop

    def _stop(self, state: _ItemState, context: Any) -> None:
        if context not in state.open_contexts:
            return
        state.open_contexts.remove(context)
        state.counter += 1
        path = self._output_dir / state.folder_name / f"custom-trace-{state.counter}.zip"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            context.tracing.stop(path=str(path))
        except Exception as exc:
            warnings.warn(f"e2e trace capture: tracing.stop failed: {exc}", stacklevel=3)
            return
        state.traces.append(path)


TRACE_RECORDER = TraceRecorder()


class TraceCapturePlugin:
    """pytest wiring for ``TRACE_RECORDER``; registered from conftest.py's ``pytest_configure``.

    Also owns the ``rep_<when>`` attributes ``screenshot_on_failure`` reads.
    """

    @pytest.fixture(scope="session")
    def browser(self, browser: Any, pytestconfig: pytest.Config) -> Any:
        """pytest-playwright's browser with every ``browser.new_context`` traced."""
        TRACE_RECORDER.configure(
            pytestconfig.getoption("output"), pytestconfig.getoption("tracing")
        )
        TRACE_RECORDER.install(browser)
        return browser

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_setup(self, item: pytest.Item) -> None:
        TRACE_RECORDER.begin_item(item.nodeid, getattr(item, "execution_count", 1))

    @pytest.hookimpl(tryfirst=True, hookwrapper=True)
    def pytest_runtest_makereport(self, item: pytest.Item, call: Any) -> Any:
        outcome = yield
        rep = outcome.get_result()
        setattr(item, f"rep_{rep.when}", rep)
        TRACE_RECORDER.record_report(rep.failed)
        if rep.when == "teardown":
            TRACE_RECORDER.end_item()
