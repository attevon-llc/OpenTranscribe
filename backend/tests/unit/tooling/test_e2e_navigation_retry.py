"""Pins the bounded ERR_NETWORK_CHANGED retry on e2e navigations (D-043), no browser needed.

Chromium cancels in-flight loads with ``net::ERR_NETWORK_CHANGED`` whenever a host interface
appears or disappears (docker compose projects starting and stopping on a shared host). The
helper retries ``page.goto`` / ``page.reload`` once for exactly that error and nothing else.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page

E2E_DIR = Path(__file__).resolve().parents[2] / "e2e"


def _load_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "navigation_retry_under_test", E2E_DIR / "navigation_retry.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


nr = _load_module()

CHANGED = "Page.goto: net::ERR_NETWORK_CHANGED at http://localhost:5173/"


class _FakePage:
    """Raises the scripted errors in order, then returns ``"response"``."""

    def __init__(self, errors: list[Exception]) -> None:
        self.errors = list(errors)
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def goto(self, url: str, **kwargs: Any) -> str:
        self.calls.append(("goto", (url,), kwargs))
        if self.errors:
            raise self.errors.pop(0)
        return "response"

    def reload(self, **kwargs: Any) -> str:
        self.calls.append(("reload", (), kwargs))
        if self.errors:
            raise self.errors.pop(0)
        return "response"


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    recorded: list[float] = []
    monkeypatch.setattr(nr, "_sleep", recorded.append)
    return recorded


@pytest.fixture
def page_class(sleeps: list[float]) -> type[_FakePage]:
    cls = type("FakePageForInstall", (_FakePage,), {})
    nr.install(cls)
    return cls


def test_network_changed_once_is_retried_and_the_second_attempt_wins(
    page_class: Any, sleeps: list[float]
) -> None:
    page = page_class([PlaywrightError(CHANGED)])
    assert page.goto("http://x/", wait_until="load") == "response"
    assert [c[0] for c in page.calls] == ["goto", "goto"]
    assert page.calls[1] == ("goto", ("http://x/",), {"wait_until": "load"})
    assert len(sleeps) == 1


def test_reload_is_covered_too(page_class: Any) -> None:
    page = page_class([PlaywrightError(CHANGED.replace("goto", "reload"))])
    assert page.reload() == "response"
    assert [c[0] for c in page.calls] == ["reload", "reload"]


def test_network_changed_on_every_attempt_still_fails(page_class: Any) -> None:
    page = page_class([PlaywrightError(CHANGED)] * 5)
    with pytest.raises(PlaywrightError, match="ERR_NETWORK_CHANGED"):
        page.goto("http://x/")
    assert len(page.calls) == nr.MAX_ATTEMPTS == 2
    assert len(page.errors) == 5 - nr.MAX_ATTEMPTS


@pytest.mark.parametrize(
    "error",
    [
        PlaywrightError("Page.goto: net::ERR_CONNECTION_REFUSED at http://x/"),
        PlaywrightError("Page.goto: net::ERR_NAME_NOT_RESOLVED at http://x/"),
        PlaywrightError("Page.goto: Timeout 30000ms exceeded."),
        RuntimeError("net::ERR_NETWORK_CHANGED but not a Playwright error"),
    ],
)
def test_every_other_failure_is_raised_at_once(
    page_class: Any, sleeps: list[float], error: Exception
) -> None:
    page = page_class([error])
    with pytest.raises(type(error)):
        page.goto("http://x/")
    assert len(page.calls) == 1
    assert sleeps == []


def test_install_is_idempotent_and_does_not_stack_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(nr, "_sleep", lambda _s: None)
    cls = type("FakePageTwice", (_FakePage,), {})
    nr.install(cls)
    nr.install(cls)
    page = cls([PlaywrightError(CHANGED)] * 9)
    with pytest.raises(PlaywrightError):
        page.goto("http://x/")
    assert len(page.calls) == nr.MAX_ATTEMPTS


def test_the_real_playwright_page_methods_are_the_ones_patched() -> None:
    """The patch targets must exist on the real class, or install() would silently do nothing."""
    assert nr.PATCHED_METHODS == ("goto", "reload")
    assert callable(Page.goto)
    assert callable(Page.reload)


def test_conftest_installs_it_on_the_real_page_class() -> None:
    conftest = (E2E_DIR / "conftest.py").read_text()
    assert "install_navigation_retry(Page)" in conftest
