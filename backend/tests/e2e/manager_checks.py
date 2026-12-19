"""Shared e2e helpers: console errors when a manager opens, and registered-user cleanup."""

from __future__ import annotations

from collections.abc import Callable

from conftest import TEST_ADMIN_EMAIL
from conftest import TEST_ADMIN_PASSWORD
from playwright.sync_api import Page
from timeouts import APP_SHELL_READY_MS


def console_errors_opening_a_manager(
    browser,
    shared_auth_state,
    base_url: str,
    open_manager: Callable[[Page], None],
    settled: Callable[[Page], None],
) -> list[str]:
    """Load the gallery in a fresh context, open a manager, wait until ``settled``, and return
    the console errors seen. The caller asserts the list is empty."""
    context = browser.new_context(
        storage_state=shared_auth_state,
        viewport={"width": 1440, "height": 950},
        ignore_https_errors=True,
    )
    page = context.new_page()
    errors: list[str] = []
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)

    page.goto(base_url)
    page.wait_for_selector(".gallery-action-buttons", timeout=APP_SHELL_READY_MS)
    open_manager(page)
    settled(page)

    page.close()
    context.close()
    return errors


def delete_registered_user(api_helper, email: str, prefixes: tuple[str, ...]) -> None:
    """Best-effort cleanup of a user a test registered (dev data hygiene).

    Only an address that starts with one of ``prefixes`` is deleted: the duplicate-email tests
    deliberately submit the shared admin address, which must survive their teardown.
    """
    if not email.strip().lower().startswith(prefixes):
        return
    try:
        api_helper.login(TEST_ADMIN_EMAIL, TEST_ADMIN_PASSWORD)
        users = api_helper.get("/api/admin/users")
        items = users if isinstance(users, list) else users.get("items", [])
        for user in items:
            if user.get("email") == email:
                api_helper.delete(f"/api/admin/users/{user['uuid']}")
                return
    except Exception:
        pass  # cleanup is best-effort; scripts/dev/cleanup-test-users.py catches strays
