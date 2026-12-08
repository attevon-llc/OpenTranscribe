"""Finding THIS run's own upload among the search results.

Every xdist worker uploads the same clip and the library holds real recordings that match the
same word, so the owned file's card is not guaranteed to be on page 1, and only the first five
cards start with their match list open (``DEFAULT_OPEN_RESULTS`` in ``SearchResultsBody``).
"""

from __future__ import annotations

import re

from playwright.sync_api import Locator
from playwright.sync_api import Page
from playwright.sync_api import expect

#: Results pages walked before the owned file is declared missing.
MAX_PAGES = 10


def owned_result_card(page: Page, file_uuid: str) -> Locator:
    """The result card of ``file_uuid``, paging forward until it is listed, match list open."""
    cards = page.locator(".results-list .result-card")
    card = cards.filter(has=page.locator(f'a[href^="/files/{file_uuid}"]'))
    next_button = page.locator(".pagination .page-btn.next")
    active_page = page.locator(".pagination .page-btn.active")
    for _ in range(MAX_PAGES):
        cards.first.wait_for(timeout=15_000)
        if card.count() or next_button.count() == 0 or next_button.is_disabled():
            break
        before = active_page.inner_text()
        next_button.click()
        expect(active_page).not_to_have_text(before)
    expect(card.first).to_be_visible(timeout=5_000)
    toggle = card.first.locator("button.matches-toggle")
    if toggle.get_attribute("aria-expanded") == "false":
        toggle.click()
    return card.first


def first_occurrence_start(card: Locator) -> float:
    """Seconds into the file at which the card's first match starts (its ``?t=`` link)."""
    href = card.locator('.occurrence-row a[href*="t="]').first.get_attribute("href") or ""
    found = re.search(r"[?&]t=([\d.]+)", href)
    assert found, f"the first match carries no start time: {href!r}"
    return float(found.group(1))
