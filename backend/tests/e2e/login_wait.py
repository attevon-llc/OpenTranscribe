"""The one wait every e2e form login ends with.

Not a test module (no ``test_`` prefix). After a login submit the SPA draws its navbar, and so
``.user-button``, on the "signing in" screen while the URL is still ``/login``; the login page
then navigates home about 250 ms later. A test that acts in that window has what it opened torn
down by the navigation. Waiting for the URL to leave
``/login`` is the deterministic signal.

Playwright: https://playwright.dev/python/docs/api/class-page#page-wait-for-url
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # Annotation only: unit tests import this module (through `_visual_capture`) in the gate
    # image, which has no playwright.
    from playwright.sync_api import Page


def wait_until_logged_in(page: Page, timeout: int = 20000) -> None:
    """Block until the page has left ``/login`` and the navbar user button is drawn."""
    page.wait_for_url(lambda url: "/login" not in url, timeout=timeout)
    page.wait_for_selector(".user-button", timeout=timeout)
