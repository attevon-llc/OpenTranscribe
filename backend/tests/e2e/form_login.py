"""One form login per module, reused as a storage state by every test in it.

Per-test form logins trip the backend's per-IP auth rate limiting. When the wider e2e suite has
already spent the rate-limit budget the login can briefly bounce; the retry here rides that
window out instead of flapping. Not a test module (no ``test_`` prefix).
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator

from conftest import E2E_STORAGE_STATE_PREFIX
from login_wait import wait_until_logged_in
from timeouts import LOGIN_FORM_READY_MS

ADMIN_EMAIL = os.environ.get("E2E_ADMIN_EMAIL", "admin@example.com")
ADMIN_PASSWORD = os.environ.get("E2E_ADMIN_PASSWORD", "password")


def form_login_with_retry(
    page,
    base_url: str,
    attempts: int = 4,
    email: str = ADMIN_EMAIL,
    password: str = ADMIN_PASSWORD,
) -> None:
    """Submit the login form, retrying through transient auth rate-limiting."""
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            page.goto(base_url)
            # Already authenticated (cookie still valid) - no form to fill.
            if page.locator(".user-button").count():
                page.wait_for_selector(".user-button", timeout=10000)
                return
            page.wait_for_selector("#email", timeout=LOGIN_FORM_READY_MS)
            page.fill("#email", email)
            page.fill("#password", password)
            page.click("button[type=submit]")
            wait_until_logged_in(page, timeout=20000)
            return
        except Exception as exc:  # retry on any login-flow failure
            last_error = exc
            # Kept deliberately: this wait IS the rate-limit backoff, not a settle for
            # something a locator could poll for (issue #431).
            page.wait_for_timeout(5000 * (attempt + 1))
    raise AssertionError(f"Could not log in via form after {attempts} attempts: {last_error}")


def logged_in_storage_state(browser, base_url: str) -> Iterator[str]:
    """Log in once and yield the path of the persisted browser storage state, removed after.

    Use as ``yield from logged_in_storage_state(browser, base_url)`` in a module-scoped fixture.
    """
    fd, state_file = tempfile.mkstemp(prefix=E2E_STORAGE_STATE_PREFIX, suffix=".json")
    try:
        os.close(fd)
        context = browser.new_context(
            viewport={"width": 1920, "height": 1080}, ignore_https_errors=True
        )
        page = context.new_page()
        form_login_with_retry(page, base_url)
        context.storage_state(path=state_file)
        page.close()
        context.close()
        yield state_file
    finally:
        if os.path.exists(state_file):
            os.unlink(state_file)


def authenticated_app_page(browser, auth_storage_state: str, base_url: str):
    """Yield a logged-in page on the app home with console errors attached, closed after.

    Use as ``yield from authenticated_app_page(browser, auth_storage_state, base_url)``.
    """
    from page_state import console_errors

    context = browser.new_context(
        storage_state=auth_storage_state,
        viewport={"width": 1920, "height": 1080},
        ignore_https_errors=True,
    )
    page = context.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    console_errors.attach(page, errors)
    page.goto(base_url)
    page.wait_for_selector(".user-button", timeout=30000)
    yield page
    page.close()
    context.close()
