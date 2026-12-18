"""``owned_result_card`` pages forward to this run's own upload and opens its match list.

The e2e helper replaces two tests that read page 1 only and failed whenever the library held
other files matching the same word (the owned card past page 1, or beyond the first five cards,
whose match lists start collapsed).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

E2E_DIR = Path(__file__).resolve().parents[2] / "e2e"
OWNED = "owned-uuid"


@pytest.fixture(scope="module")
def search_results():
    # search_results.py imports playwright at module level; the gate's test image installs none.
    pytest.importorskip(
        "playwright.sync_api", reason="e2e helper imports playwright; not in the test image"
    )
    spec = importlib.util.spec_from_file_location(
        "e2e_search_results", E2E_DIR / "search_results.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    yield module
    sys.modules.pop(spec.name, None)


class FakeSite:
    """Results pages: ``owned_on`` is the 1-based page that lists the owned file."""

    def __init__(self, owned_on: int, pages: int, collapsed: bool) -> None:
        self.page_no = 1
        self.pages = pages
        self.owned_on = owned_on
        self.expanded = not collapsed
        self.toggle_clicks = 0


class FakeLocator:
    def __init__(self, site: FakeSite, kind: str) -> None:
        self.site = site
        self.kind = kind

    @property
    def first(self) -> FakeLocator:
        return self

    def filter(self, has: object) -> FakeLocator:
        return FakeLocator(self.site, "owned-card")

    def locator(self, selector: str) -> FakeLocator:
        return FakeLocator(self.site, "toggle" if "matches-toggle" in selector else "other")

    def wait_for(self, timeout: int = 0) -> None:
        return None

    def count(self) -> int:
        site = self.site
        if self.kind == "owned-card":
            return 1 if site.page_no == site.owned_on else 0
        if self.kind == "next":
            return 1 if site.page_no < site.pages else 0
        return 1

    def is_disabled(self) -> bool:
        return False

    def inner_text(self) -> str:
        return str(self.site.page_no)

    def click(self) -> None:
        if self.kind == "next":
            self.site.page_no += 1
        elif self.kind == "toggle":
            self.site.toggle_clicks += 1
            self.site.expanded = True

    def get_attribute(self, name: str) -> str:
        return "true" if self.site.expanded else "false"


class FakePage:
    def __init__(self, site: FakeSite) -> None:
        self.site = site

    def locator(self, selector: str) -> FakeLocator:
        if selector.endswith(".page-btn.next"):
            return FakeLocator(self.site, "next")
        if selector.endswith(".page-btn.active"):
            return FakeLocator(self.site, "active")
        if selector.startswith("a[href"):
            return FakeLocator(self.site, "link")
        return FakeLocator(self.site, "cards")


@pytest.fixture(autouse=True)
def _expectations_are_immediate(monkeypatch, search_results):
    """``expect`` polls a real page; here every locator already shows its final state."""

    class _Expect:
        def __init__(self, locator: FakeLocator) -> None:
            self.locator = locator

        def to_be_visible(self, timeout: int = 0) -> None:
            assert self.locator.count() == 1, "the owned card is not listed"

        def not_to_have_text(self, text: str) -> None:
            assert self.locator.inner_text() != text, "still on the same results page"

    monkeypatch.setattr(search_results, "expect", _Expect)


def test_pages_forward_until_the_owned_card_is_listed(search_results):
    site = FakeSite(owned_on=3, pages=5, collapsed=False)

    search_results.owned_result_card(FakePage(site), OWNED)

    assert site.page_no == 3


def test_opens_a_match_list_that_started_collapsed(search_results):
    site = FakeSite(owned_on=1, pages=1, collapsed=True)

    search_results.owned_result_card(FakePage(site), OWNED)

    assert site.toggle_clicks == 1
    assert site.expanded


def test_leaves_an_open_match_list_alone(search_results):
    site = FakeSite(owned_on=1, pages=1, collapsed=False)

    search_results.owned_result_card(FakePage(site), OWNED)

    assert site.toggle_clicks == 0


def test_a_file_missing_from_every_page_fails_after_the_last_page(search_results):
    site = FakeSite(owned_on=99, pages=2, collapsed=False)

    with pytest.raises(AssertionError, match="not listed"):
        search_results.owned_result_card(FakePage(site), OWNED)

    assert site.page_no == 2
